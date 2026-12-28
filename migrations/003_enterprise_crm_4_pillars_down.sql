-- Migration 003 DOWN: Clean Rollback of Enterprise ISO CRM 4 Pillars + RBAC Grants
-- Strict child-before-parent drop order so rollback succeeds with PRAGMA foreign_keys=ON.
-- Note: SQLite FTS5 triggers and virtual tables (capability_scopes_fts,
-- knowledge_document_catalog_fts) are dropped BEFORE running this file in
-- src/knowledge/schema_migrations.py::downgrade_enterprise_schema().

DROP INDEX IF EXISTS idx_rbac_grants_lookup;

DROP INDEX IF EXISTS idx_quote_items_org;
DROP INDEX IF EXISTS idx_quote_items_quote;
DROP INDEX IF EXISTS idx_quotes_engagement;
DROP INDEX IF EXISTS idx_quotes_customer;
DROP INDEX IF EXISTS idx_quotes_owner;
DROP INDEX IF EXISTS idx_pricing_service_code;
DROP INDEX IF EXISTS idx_pricing_org_group;

DROP INDEX IF EXISTS idx_cap_scopes_hs_hint;
DROP INDEX IF EXISTS idx_cap_scopes_std_norm;
DROP INDEX IF EXISTS idx_cap_scopes_cert;
DROP INDEX IF EXISTS idx_cap_scopes_org_subtype;
DROP INDEX IF EXISTS idx_cap_cert_refs_cert;
DROP INDEX IF EXISTS idx_cap_certs_org_status;
DROP INDEX IF EXISTS idx_provider_orgs_priority;

DROP INDEX IF EXISTS idx_kdc_doc_code;
DROP INDEX IF EXISTS idx_kdc_visibility;
DROP INDEX IF EXISTS idx_kdc_category_status;

DROP INDEX IF EXISTS idx_crm_folder_artifacts_eng;
DROP INDEX IF EXISTS idx_crm_folder_artifacts_node;
DROP INDEX IF EXISTS idx_crm_folder_nodes_parent;
DROP INDEX IF EXISTS idx_crm_folder_nodes_engagement;
DROP INDEX IF EXISTS idx_crm_folder_nodes_customer;
DROP INDEX IF EXISTS idx_crm_engagements_delivery_task;
DROP INDEX IF EXISTS idx_crm_engagements_sales_session;
DROP INDEX IF EXISTS idx_crm_engagements_expert;
DROP INDEX IF EXISTS idx_crm_engagements_owner;
DROP INDEX IF EXISTS idx_crm_engagements_customer;
DROP INDEX IF EXISTS idx_crm_customers_tax;
DROP INDEX IF EXISTS idx_crm_customers_owner;

DROP TABLE IF EXISTS rbac_resource_grants;

DROP TABLE IF EXISTS multi_org_quote_items;
DROP TABLE IF EXISTS multi_org_quotes;
DROP TABLE IF EXISTS service_pricing_catalog;

DROP TABLE IF EXISTS capability_scopes;
DROP TABLE IF EXISTS capability_certificate_legal_refs;
DROP TABLE IF EXISTS capability_certificates;
DROP TABLE IF EXISTS capability_subtypes;
DROP TABLE IF EXISTS capability_groups;
DROP TABLE IF EXISTS provider_organizations;

DROP TABLE IF EXISTS knowledge_document_catalog;

DROP TABLE IF EXISTS crm_folder_artifacts;
DROP TABLE IF EXISTS crm_folder_nodes;
DROP TABLE IF EXISTS crm_engagements;
DROP TABLE IF EXISTS crm_customers;
