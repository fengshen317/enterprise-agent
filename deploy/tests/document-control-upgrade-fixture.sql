-- 仅用于 0041 的隔离演练库，需要同时保留已签收的现行版和在办候选版。
\set owner '41000000-0000-0000-0000-000000000001'
\set reviewer '41000000-0000-0000-0000-000000000002'
\set reader '41000000-0000-0000-0000-000000000003'
\set workspace '41000000-0000-0000-0000-000000000004'
\set library '41000000-0000-0000-0000-000000000005'
\set current '41000000-0000-0000-0000-000000000006'
\set candidate '41000000-0000-0000-0000-000000000007'
\set issue '41000000-0000-0000-0000-000000000008'

BEGIN;

INSERT INTO users (id, username, display_name, password_hash) VALUES
    (:'owner', 'release-control-owner', '发布演练资料员', '$argon2id$unused-fixture-for-release'),
    (:'reviewer', 'release-control-reviewer', '发布演练审核人', '$argon2id$unused-fixture-for-release'),
    (:'reader', 'release-control-reader', '发布演练读者', '$argon2id$unused-fixture-for-release');

INSERT INTO workspaces (id, slug, name, created_by_user_id)
VALUES (:'workspace', 'release-document-control', '文控升级演练', :'owner');

INSERT INTO workspace_memberships (workspace_id, user_id, role) VALUES
    (:'workspace', :'owner', 'admin'), (:'workspace', :'reviewer', 'admin'), (:'workspace', :'reader', 'member');

INSERT INTO knowledge_bases (id, workspace_id, owner_user_id, name, status, backend, control_kind, control_owner)
VALUES (:'library', :'workspace', :'owner', '原有质量部库', 'ready', 'native', 'department', '质量部');

INSERT INTO knowledge_documents (
    id, kb_id, workspace_id, uploaded_by_user_id, name, sha256, status, object_key, restricted,
    version_root_id, version_number, is_current, published_at
) VALUES
    (:'current', :'library', :'workspace', :'owner', '检验规范.docx', repeat('1', 64), 'ready',
     'fixture-control/current.docx', true, NULL, 1, true, '2026-01-01T08:00:00Z'),
    (:'candidate', :'library', :'workspace', :'owner', '检验规范.docx', repeat('2', 64), 'ready',
     'fixture-control/candidate.docx', true, :'current', 2, false, NULL);

INSERT INTO knowledge_document_grants (document_id, user_id, workspace_id) VALUES
    (:'current', :'reviewer', :'workspace'), (:'current', :'reader', :'workspace'),
    (:'candidate', :'reviewer', :'workspace'), (:'candidate', :'reader', :'workspace');

INSERT INTO document_control_revisions (
    document_id, workspace_id, reviewer_id, status, expected_current_id, submitted_at, decided_at
) VALUES
    (:'current', :'workspace', :'reviewer', 'released', NULL, '2026-01-01T06:00:00Z', '2026-01-01T07:00:00Z'),
    (:'candidate', :'workspace', :'reviewer', 'review', :'current', '2026-01-02T06:00:00Z', NULL);

INSERT INTO document_control_issues (id, document_id, workspace_id, released_at)
VALUES (:'issue', :'current', :'workspace', '2026-01-01T08:00:00Z');

INSERT INTO document_control_receipts (issue_id, user_id, workspace_id, acknowledged_at)
VALUES (:'issue', :'reader', :'workspace', '2026-01-01T09:00:00Z');

INSERT INTO document_control_events (
    id, document_id, workspace_id, actor_id, event_type, occurred_at, reviewer_id, expected_current_id, issue_id
) VALUES
    ('41000000-0000-0000-0000-000000000009', :'current', :'workspace', :'reader', 'acknowledged',
     '2026-01-01T09:00:00Z', NULL, NULL, :'issue'),
    ('41000000-0000-0000-0000-000000000010', :'candidate', :'workspace', :'owner', 'submitted',
     '2026-01-02T06:00:00Z', :'reviewer', :'current', NULL);

COMMIT;
