-- 仅供隔离发布数据库使用。固定记录用于验证退役状态变化。
INSERT INTO users (id, username, display_name, password_hash)
VALUES ('40000000-0000-0000-0000-000000000001', 'retirement-probe', '退役演练', '$argon2id$unused-fixture-for-release');

INSERT INTO workspaces (id, slug, name, created_by_user_id)
VALUES ('40000000-0000-0000-0000-000000000002', 'retirement-probe', '退役演练',
        '40000000-0000-0000-0000-000000000001');

INSERT INTO workspace_memberships (workspace_id, user_id, role)
VALUES ('40000000-0000-0000-0000-000000000002', '40000000-0000-0000-0000-000000000001', 'admin');

INSERT INTO knowledge_bases (id, workspace_id, owner_user_id, name, status, backend)
VALUES ('40000000-0000-0000-0000-000000000003', '40000000-0000-0000-0000-000000000002',
        '40000000-0000-0000-0000-000000000001', '退役演练', 'ready', 'ragflow');
