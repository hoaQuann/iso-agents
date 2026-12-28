-- Migration 003 UP: Enterprise ISO CRM 4 Pillars + Granular RBAC Grants
-- ANSI SQL compatible with SQLite 3.35+ (WAL, PRAGMA foreign_keys=ON) and PostgreSQL (Supabase / Neon)
-- Executed via src/knowledge/schema_migrations.py (adapts `id INTEGER PRIMARY KEY` on PostgreSQL
-- and provisions SQLite FTS5 virtual tables + sync triggers).
-- Preserves 100% backward compatibility with all 42 existing tables.

-- ============================================================================
-- Pillar 1: crm_* (Customers, Engagements, 2-Tier Folder Tree, Drive Sync)
-- ============================================================================

CREATE TABLE IF NOT EXISTS crm_customers (
    customer_id TEXT PRIMARY KEY,
    customer_code TEXT NOT NULL UNIQUE,
    short_name TEXT NOT NULL,
    company_name TEXT NOT NULL,
    tax_code TEXT NOT NULL DEFAULT '',
    industry_sector_code TEXT NOT NULL DEFAULT '',
    sales_company_key TEXT NOT NULL DEFAULT '',
    owner_id TEXT NOT NULL DEFAULT 'admin',
    drive_root_folder_name TEXT NOT NULL DEFAULT '',
    drive_root_folder_id TEXT NOT NULL DEFAULT '',
    local_root_path TEXT NOT NULL DEFAULT '',
    sync_status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (sync_status IN ('PENDING', 'SYNCED', 'OUT_OF_SYNC', 'ERROR', 'DRY_RUN')),
    last_synced_at TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS crm_engagements (
    engagement_id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES crm_customers(customer_id) ON DELETE CASCADE,
    engagement_code TEXT NOT NULL UNIQUE,
    service_type TEXT NOT NULL,
    activity_group TEXT NOT NULL DEFAULT 'CONSULTING'
        CHECK (activity_group IN ('TESTING', 'CERTIFICATION', 'TRAINING', 'CONSULTING')),
    standards_json TEXT NOT NULL DEFAULT '[]',
    sales_session_id TEXT NOT NULL DEFAULT '',
    delivery_task_id TEXT NOT NULL DEFAULT '',
    hitl_stage TEXT NOT NULL DEFAULT 'NONE'
        CHECK (hitl_stage IN ('NONE', 'HITL_1_PLAN', 'HITL_2_DOCS', 'HITL_3_FORMS', 'HANDED_OVER')),
    lifecycle_status TEXT NOT NULL DEFAULT 'LEAD'
        CHECK (lifecycle_status IN ('LEAD', 'QUOTED', 'CONTRACTED', 'IN_DELIVERY', 'COMPLETED', 'ARCHIVED')),
    owner_id TEXT NOT NULL DEFAULT 'admin',
    assigned_expert_id TEXT NOT NULL DEFAULT '',
    folder_name TEXT NOT NULL DEFAULT '',
    drive_folder_id TEXT NOT NULL DEFAULT '',
    local_folder_path TEXT NOT NULL DEFAULT '',
    sync_status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (sync_status IN ('PENDING', 'SYNCED', 'OUT_OF_SYNC', 'ERROR', 'DRY_RUN')),
    last_synced_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS crm_folder_nodes (
    node_id TEXT PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES crm_customers(customer_id) ON DELETE CASCADE,
    engagement_id TEXT REFERENCES crm_engagements(engagement_id) ON DELETE CASCADE,
    parent_node_id TEXT REFERENCES crm_folder_nodes(node_id) ON DELETE CASCADE,
    tier_level INTEGER NOT NULL DEFAULT 1 CHECK (tier_level IN (1, 2, 3)),
    subfolder_role TEXT NOT NULL DEFAULT 'CUSTOMER_ROOT'
        CHECK (subfolder_role IN (
            'CUSTOMER_ROOT',
            'ENGAGEMENT_ROOT',
            'SALES_DOCS',
            'CUSTOMER_DOCS',
            'DELIVERY_DRAFTS',
            'FINAL_HANDOVER'
        )),
    folder_name TEXT NOT NULL,
    relative_path TEXT NOT NULL UNIQUE,
    drive_parent_root_label TEXT NOT NULL DEFAULT '99_DU_AN_KHACH_HANG_DAU_RA',
    drive_folder_id TEXT NOT NULL DEFAULT '',
    drive_web_link TEXT NOT NULL DEFAULT '',
    local_path TEXT NOT NULL DEFAULT '',
    sync_status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (sync_status IN ('PENDING', 'SYNCED', 'OUT_OF_SYNC', 'ERROR', 'DRY_RUN')),
    sync_error TEXT NOT NULL DEFAULT '',
    last_synced_at TEXT NOT NULL DEFAULT '',
    owner_id TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS crm_folder_artifacts (
    artifact_link_id TEXT PRIMARY KEY,
    node_id TEXT NOT NULL REFERENCES crm_folder_nodes(node_id) ON DELETE CASCADE,
    engagement_id TEXT NOT NULL REFERENCES crm_engagements(engagement_id) ON DELETE CASCADE,
    source_table TEXT NOT NULL DEFAULT '',
    source_record_id TEXT NOT NULL DEFAULT '',
    file_name TEXT NOT NULL,
    mime_type TEXT NOT NULL DEFAULT '',
    drive_file_id TEXT NOT NULL DEFAULT '',
    drive_web_link TEXT NOT NULL DEFAULT '',
    local_file_path TEXT NOT NULL DEFAULT '',
    content_sha256 TEXT NOT NULL DEFAULT '',
    sync_status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (sync_status IN ('PENDING', 'SYNCED', 'OUT_OF_SYNC', 'ERROR', 'DRY_RUN')),
    owner_id TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- ============================================================================
-- Pillar 2: knowledge_document_catalog (AI Knowledge Hub + Drive Metadata)
-- ============================================================================

CREATE TABLE IF NOT EXISTS knowledge_document_catalog (
    id INTEGER PRIMARY KEY,
    doc_id TEXT NOT NULL UNIQUE,
    doc_code TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'STANDARD'
        CHECK (category IN ('STANDARD', 'LEGAL', 'CAPABILITY', 'TEMPLATE', 'METHODOLOGY', 'SALES_PLAYBOOK', 'OTHER')),
    rag_bucket TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    summary_vi TEXT NOT NULL DEFAULT '',
    drive_file_id TEXT NOT NULL DEFAULT '',
    drive_web_link TEXT NOT NULL DEFAULT '',
    source_file_path TEXT NOT NULL DEFAULT '',
    issuer_org TEXT NOT NULL DEFAULT '',
    effective_date TEXT NOT NULL DEFAULT '',
    expiry_date TEXT NOT NULL DEFAULT '',
    validity_status TEXT NOT NULL DEFAULT 'ACTIVE'
        CHECK (validity_status IN ('ACTIVE', 'EXPIRING_SOON', 'EXPIRED', 'DRAFT', 'ARCHIVED')),
    publish_status TEXT NOT NULL DEFAULT 'PUBLISHED'
        CHECK (publish_status IN ('DRAFT', 'PUBLISHED', 'INTERNAL_ONLY', 'ARCHIVED')),
    visibility_scope TEXT NOT NULL DEFAULT 'GENERAL'
        CHECK (visibility_scope IN ('GENERAL', 'SALES_ONLY', 'EXPERT_ONLY', 'ADMIN_ONLY', 'RESTRICTED')),
    required_permission TEXT NOT NULL DEFAULT '',
    owner_id TEXT NOT NULL DEFAULT 'admin',
    content_sha256 TEXT NOT NULL DEFAULT '',
    search_text_ascii TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- ============================================================================
-- Pillar 3: provider_organizations & capability_* (Multi-Org Capability Matrix)
-- ============================================================================

CREATE TABLE IF NOT EXISTS provider_organizations (
    org_id TEXT PRIMARY KEY,
    org_code TEXT NOT NULL UNIQUE,
    org_name TEXT NOT NULL,
    org_type TEXT NOT NULL DEFAULT 'CERT_BODY'
        CHECK (org_type IN ('CERT_BODY', 'TESTING_LAB', 'INSPECTION_BODY', 'CALIBRATION_BODY', 'TRAINING_CONSULTING', 'PARTNER')),
    is_priority INTEGER NOT NULL DEFAULT 0 CHECK (is_priority IN (0, 1)),
    priority_rank INTEGER NOT NULL DEFAULT 100,
    tax_code TEXT NOT NULL DEFAULT '',
    website_url TEXT NOT NULL DEFAULT '',
    drive_folder_id TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS capability_groups (
    group_code TEXT PRIMARY KEY,
    group_name_vi TEXT NOT NULL,
    activity_group TEXT NOT NULL DEFAULT 'CERTIFICATION'
        CHECK (activity_group IN ('TESTING', 'CERTIFICATION', 'TRAINING', 'CONSULTING')),
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS capability_subtypes (
    subtype_code TEXT PRIMARY KEY,
    group_code TEXT NOT NULL REFERENCES capability_groups(group_code) ON DELETE CASCADE,
    subtype_name_vi TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS capability_certificates (
    cert_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES provider_organizations(org_id) ON DELETE CASCADE,
    cert_number TEXT NOT NULL,
    doc_type TEXT NOT NULL DEFAULT 'Giấy chứng nhận',
    registration_number TEXT NOT NULL DEFAULT '',
    issuing_authority TEXT NOT NULL DEFAULT '',
    signed_date TEXT NOT NULL DEFAULT '',
    validity_years REAL,
    is_perpetual INTEGER NOT NULL DEFAULT 0 CHECK (is_perpetual IN (0, 1)),
    expiry_date TEXT NOT NULL DEFAULT '',
    validity_status TEXT NOT NULL DEFAULT 'ACTIVE'
        CHECK (validity_status IN ('ACTIVE', 'EXPIRING_SOON', 'EXPIRED', 'SUSPENDED', 'REVOKED')),
    publish_status TEXT NOT NULL DEFAULT 'PUBLISHED'
        CHECK (publish_status IN ('DRAFT', 'PUBLISHED', 'ARCHIVED')),
    attachment_pdf_url TEXT NOT NULL DEFAULT '',
    drive_file_id TEXT NOT NULL DEFAULT '',
    drive_web_link TEXT NOT NULL DEFAULT '',
    source_sheet_name TEXT NOT NULL DEFAULT '',
    notes_vi TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(org_id, cert_number)
);

CREATE TABLE IF NOT EXISTS capability_certificate_legal_refs (
    ref_id TEXT PRIMARY KEY,
    cert_id TEXT NOT NULL REFERENCES capability_certificates(cert_id) ON DELETE CASCADE,
    legal_doc_number TEXT NOT NULL,
    legal_signed_date TEXT NOT NULL DEFAULT '',
    legal_url TEXT NOT NULL DEFAULT '',
    linked_legal_doc_code TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS capability_scopes (
    id INTEGER PRIMARY KEY,
    scope_uid TEXT NOT NULL UNIQUE,
    org_id TEXT NOT NULL REFERENCES provider_organizations(org_id) ON DELETE CASCADE,
    cert_id TEXT REFERENCES capability_certificates(cert_id) ON DELETE SET NULL,
    cert_number TEXT NOT NULL DEFAULT '',
    group_code TEXT NOT NULL DEFAULT '',
    subtype_code TEXT NOT NULL DEFAULT '',
    capability_name_vi TEXT NOT NULL,
    test_method_vi TEXT NOT NULL DEFAULT '',
    standard_code TEXT NOT NULL DEFAULT '',
    standard_code_norm TEXT NOT NULL DEFAULT '',
    iaf_ea_code TEXT NOT NULL DEFAULT '',
    hs_code_hint TEXT NOT NULL DEFAULT '',
    search_text_ascii TEXT NOT NULL DEFAULT '',
    source_sheet_name TEXT NOT NULL DEFAULT '',
    source_row_num INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- ============================================================================
-- Pillar 4: service_pricing_catalog & multi_org_quotes* (Pricing & FX Quotes)
-- ============================================================================

CREATE TABLE IF NOT EXISTS service_pricing_catalog (
    catalog_item_id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES provider_organizations(org_id) ON DELETE CASCADE,
    activity_group TEXT NOT NULL
        CHECK (activity_group IN ('TESTING', 'CERTIFICATION', 'TRAINING', 'CONSULTING')),
    service_code TEXT NOT NULL,
    service_name_vi TEXT NOT NULL,
    scale_tier TEXT NOT NULL DEFAULT 'ALL',
    unit_label TEXT NOT NULL DEFAULT 'Gói',
    base_currency TEXT NOT NULL DEFAULT 'VND',
    cost_price REAL NOT NULL DEFAULT 0.0 CHECK (cost_price >= 0),
    sell_price REAL NOT NULL DEFAULT 0.0 CHECK (sell_price >= 0),
    annual_surveillance_cost REAL NOT NULL DEFAULT 0.0 CHECK (annual_surveillance_cost >= 0),
    annual_surveillance_sell REAL NOT NULL DEFAULT 0.0 CHECK (annual_surveillance_sell >= 0),
    iaf_fee_vnd REAL NOT NULL DEFAULT 0.0 CHECK (iaf_fee_vnd >= 0),
    vat_rate_percent REAL NOT NULL DEFAULT 5.0 CHECK (vat_rate_percent >= 0 AND vat_rate_percent <= 100),
    max_discount_pct REAL NOT NULL DEFAULT 10.0 CHECK (max_discount_pct >= 0 AND max_discount_pct <= 100),
    lead_time_days INTEGER NOT NULL DEFAULT 0 CHECK (lead_time_days >= 0),
    effective_from TEXT NOT NULL DEFAULT '',
    effective_to TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    notes_vi TEXT NOT NULL DEFAULT '',
    updated_by TEXT NOT NULL DEFAULT 'admin',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(org_id, activity_group, service_code, scale_tier)
);

CREATE TABLE IF NOT EXISTS multi_org_quotes (
    quote_id TEXT PRIMARY KEY,
    quote_code TEXT NOT NULL UNIQUE,
    owner_id TEXT NOT NULL DEFAULT 'admin',
    customer_id TEXT REFERENCES crm_customers(customer_id) ON DELETE SET NULL,
    engagement_id TEXT REFERENCES crm_engagements(engagement_id) ON DELETE SET NULL,
    sales_session_id TEXT NOT NULL DEFAULT '',
    title_vi TEXT NOT NULL DEFAULT '',
    display_currency TEXT NOT NULL DEFAULT 'VND' CHECK (display_currency IN ('VND', 'USD', 'BOTH')),
    vcb_currency_code TEXT NOT NULL DEFAULT 'USD',
    vcb_buy_cash REAL NOT NULL DEFAULT 0.0 CHECK (vcb_buy_cash >= 0),
    vcb_buy_transfer REAL NOT NULL DEFAULT 0.0 CHECK (vcb_buy_transfer >= 0),
    vcb_sell_rate REAL NOT NULL DEFAULT 25940.0 CHECK (vcb_sell_rate > 0),
    vcb_rate_source TEXT NOT NULL DEFAULT 'FALLBACK_OFFLINE',
    vcb_updated_at TEXT NOT NULL DEFAULT '',
    requested_discount_pct REAL NOT NULL DEFAULT 0.0 CHECK (requested_discount_pct >= 0 AND requested_discount_pct <= 100),
    max_allowed_discount_pct REAL NOT NULL DEFAULT 10.0 CHECK (max_allowed_discount_pct >= 0 AND max_allowed_discount_pct <= 100),
    discount_approved_by TEXT NOT NULL DEFAULT '',
    total_cost_vnd REAL NOT NULL DEFAULT 0.0 CHECK (total_cost_vnd >= 0),
    total_sell_before_vat_vnd REAL NOT NULL DEFAULT 0.0 CHECK (total_sell_before_vat_vnd >= 0),
    total_sell_after_vat_vnd REAL NOT NULL DEFAULT 0.0 CHECK (total_sell_after_vat_vnd >= 0),
    total_sell_usd REAL NOT NULL DEFAULT 0.0 CHECK (total_sell_usd >= 0),
    status TEXT NOT NULL DEFAULT 'DRAFT',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS multi_org_quote_items (
    quote_item_id TEXT PRIMARY KEY,
    quote_id TEXT NOT NULL REFERENCES multi_org_quotes(quote_id) ON DELETE CASCADE,
    org_id TEXT NOT NULL REFERENCES provider_organizations(org_id),
    catalog_item_id TEXT REFERENCES service_pricing_catalog(catalog_item_id) ON DELETE SET NULL,
    activity_group TEXT NOT NULL
        CHECK (activity_group IN ('TESTING', 'CERTIFICATION', 'TRAINING', 'CONSULTING')),
    service_code TEXT NOT NULL,
    service_name_vi TEXT NOT NULL,
    quantity REAL NOT NULL DEFAULT 1.0 CHECK (quantity > 0),
    unit_label TEXT NOT NULL DEFAULT 'Gói',
    original_currency TEXT NOT NULL DEFAULT 'VND',
    vcb_sell_rate_applied REAL NOT NULL DEFAULT 25940.0 CHECK (vcb_sell_rate_applied > 0),
    unit_cost_vnd REAL NOT NULL DEFAULT 0.0 CHECK (unit_cost_vnd >= 0),
    unit_sell_vnd REAL NOT NULL DEFAULT 0.0 CHECK (unit_sell_vnd >= 0),
    discount_pct REAL NOT NULL DEFAULT 0.0 CHECK (discount_pct >= 0 AND discount_pct <= 100),
    max_discount_pct REAL NOT NULL DEFAULT 10.0 CHECK (max_discount_pct >= 0 AND max_discount_pct <= 100),
    line_cost_vnd REAL NOT NULL DEFAULT 0.0 CHECK (line_cost_vnd >= 0),
    line_sell_vnd REAL NOT NULL DEFAULT 0.0 CHECK (line_sell_vnd >= 0),
    line_sell_usd REAL NOT NULL DEFAULT 0.0 CHECK (line_sell_usd >= 0),
    is_selected INTEGER NOT NULL DEFAULT 0 CHECK (is_selected IN (0, 1)),
    notes_vi TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- ============================================================================
-- Cross-Cutting: Granular RBAC Fail-Closed Resource Exception Grants
-- ============================================================================

CREATE TABLE IF NOT EXISTS rbac_resource_grants (
    grant_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    resource_type TEXT NOT NULL
        CHECK (resource_type IN (
            'PRICING_COST',
            'PRICING_COMMERCIAL',
            'QUOTE',
            'KNOWLEDGE_DOC',
            'CAPABILITY_DOC',
            'CRM_ENGAGEMENT'
        )),
    resource_id TEXT NOT NULL DEFAULT '*',
    can_read INTEGER NOT NULL DEFAULT 0 CHECK (can_read IN (0, 1)),
    can_write INTEGER NOT NULL DEFAULT 0 CHECK (can_write IN (0, 1)),
    can_view_cost_price INTEGER NOT NULL DEFAULT 0 CHECK (can_view_cost_price IN (0, 1)),
    max_discount_pct_override REAL
        CHECK (max_discount_pct_override IS NULL OR (max_discount_pct_override >= 0 AND max_discount_pct_override <= 100)),
    granted_by TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    expires_at TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(user_id, resource_type, resource_id)
);

-- ============================================================================
-- Indexes
-- ============================================================================

CREATE INDEX IF NOT EXISTS idx_crm_customers_owner ON crm_customers(owner_id);
CREATE INDEX IF NOT EXISTS idx_crm_customers_tax ON crm_customers(tax_code);
CREATE INDEX IF NOT EXISTS idx_crm_engagements_customer ON crm_engagements(customer_id);
CREATE INDEX IF NOT EXISTS idx_crm_engagements_owner ON crm_engagements(owner_id);
CREATE INDEX IF NOT EXISTS idx_crm_engagements_expert ON crm_engagements(assigned_expert_id);
CREATE INDEX IF NOT EXISTS idx_crm_engagements_sales_session ON crm_engagements(sales_session_id);
CREATE INDEX IF NOT EXISTS idx_crm_engagements_delivery_task ON crm_engagements(delivery_task_id);
CREATE INDEX IF NOT EXISTS idx_crm_folder_nodes_customer ON crm_folder_nodes(customer_id, tier_level);
CREATE INDEX IF NOT EXISTS idx_crm_folder_nodes_engagement ON crm_folder_nodes(engagement_id);
CREATE INDEX IF NOT EXISTS idx_crm_folder_nodes_parent ON crm_folder_nodes(parent_node_id);
CREATE INDEX IF NOT EXISTS idx_crm_folder_artifacts_node ON crm_folder_artifacts(node_id);
CREATE INDEX IF NOT EXISTS idx_crm_folder_artifacts_eng ON crm_folder_artifacts(engagement_id);

CREATE INDEX IF NOT EXISTS idx_kdc_category_status ON knowledge_document_catalog(category, publish_status, validity_status);
CREATE INDEX IF NOT EXISTS idx_kdc_visibility ON knowledge_document_catalog(visibility_scope);
CREATE INDEX IF NOT EXISTS idx_kdc_doc_code ON knowledge_document_catalog(doc_code);

CREATE INDEX IF NOT EXISTS idx_provider_orgs_priority ON provider_organizations(is_priority DESC, priority_rank ASC);
CREATE INDEX IF NOT EXISTS idx_cap_certs_org_status ON capability_certificates(org_id, validity_status, publish_status);
CREATE INDEX IF NOT EXISTS idx_cap_cert_refs_cert ON capability_certificate_legal_refs(cert_id);
CREATE INDEX IF NOT EXISTS idx_cap_scopes_org_subtype ON capability_scopes(org_id, subtype_code);
CREATE INDEX IF NOT EXISTS idx_cap_scopes_cert ON capability_scopes(cert_id);
CREATE INDEX IF NOT EXISTS idx_cap_scopes_std_norm ON capability_scopes(standard_code_norm);
CREATE INDEX IF NOT EXISTS idx_cap_scopes_hs_hint ON capability_scopes(hs_code_hint);

CREATE INDEX IF NOT EXISTS idx_pricing_org_group ON service_pricing_catalog(org_id, activity_group, is_active);
CREATE INDEX IF NOT EXISTS idx_pricing_service_code ON service_pricing_catalog(service_code);
CREATE INDEX IF NOT EXISTS idx_quotes_owner ON multi_org_quotes(owner_id);
CREATE INDEX IF NOT EXISTS idx_quotes_customer ON multi_org_quotes(customer_id);
CREATE INDEX IF NOT EXISTS idx_quotes_engagement ON multi_org_quotes(engagement_id);
CREATE INDEX IF NOT EXISTS idx_quote_items_quote ON multi_org_quote_items(quote_id);
CREATE INDEX IF NOT EXISTS idx_quote_items_org ON multi_org_quote_items(org_id);

CREATE INDEX IF NOT EXISTS idx_rbac_grants_lookup ON rbac_resource_grants(user_id, resource_type, is_active);
