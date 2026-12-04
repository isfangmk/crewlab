"""bootstrap complete schema

Revision ID: f4e776987cdc
Revises: 1734156122da
Create Date: 2026-12-03 19:47:41.942821

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from app.models.base import AwareDateTime

# revision identifiers, used by Alembic.
revision: str = 'f4e776987cdc'
down_revision: Union[str, Sequence[str], None] = '1734156122da'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """建全业务表；存量库已建过表时整段跳过（其 schema 与 baseline 相同）。"""
    # 存量库由 baseline stamp 而来、表已存在；新库为空则执行下面的建表。
    # 这是迁移的幂等入口，不是业务代码的兼容分支。
    bind = op.get_bind()
    if sa.inspect(bind).has_table('tenants'):
        return
    op.create_table('approval_rules',
    sa.Column('id', sa.String(length=64), nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('tool_pattern', sa.String(length=256), nullable=False),
    sa.Column('agent_id', sa.String(length=128), nullable=True),
    sa.Column('risk', sa.String(length=32), nullable=True),
    sa.Column('action', sa.String(length=32), nullable=False),
    sa.Column('priority', sa.Integer(), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('tenants',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('slug', sa.String(length=64), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('name')
    )
    op.create_index(op.f('ix_tenants_slug'), 'tenants', ['slug'], unique=True)
    op.create_table('app_settings',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('key', sa.String(length=128), nullable=False),
    sa.Column('value', sa.Text(), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'key', name='uq_appsetting_tenant_key')
    )
    op.create_index(op.f('ix_app_settings_tenant_id'), 'app_settings', ['tenant_id'], unique=False)
    op.create_table('approvals',
    sa.Column('id', sa.String(length=64), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('confirmation_fc_id', sa.String(length=128), nullable=False),
    sa.Column('tool_call_id', sa.String(length=128), nullable=False),
    sa.Column('tool_name', sa.String(length=128), nullable=False),
    sa.Column('kind', sa.String(length=64), nullable=False),
    sa.Column('title', sa.String(length=256), nullable=False),
    sa.Column('summary', sa.Text(), nullable=False),
    sa.Column('payload', sa.Text(), nullable=False),
    sa.Column('hint', sa.Text(), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('proposed_by', sa.Integer(), nullable=False),
    sa.Column('approved_by', sa.Integer(), nullable=True),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('decision_reason', sa.Text(), nullable=True),
    sa.Column('result', sa.Text(), nullable=True),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('decided_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('executed_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('confirmation_fc_id')
    )
    op.create_index(op.f('ix_approvals_session_id'), 'approvals', ['session_id'], unique=False)
    op.create_index(op.f('ix_approvals_tenant_id'), 'approvals', ['tenant_id'], unique=False)
    op.create_table('audit_logs',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('actor_user_id', sa.Integer(), nullable=True),
    sa.Column('action', sa.String(length=64), nullable=False),
    sa.Column('resource_type', sa.String(length=64), nullable=False),
    sa.Column('resource_id', sa.String(length=128), nullable=False),
    sa.Column('detail_json', sa.Text(), nullable=False),
    sa.Column('request_id', sa.String(length=64), nullable=True),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_audit_logs_action'), 'audit_logs', ['action'], unique=False)
    op.create_index(op.f('ix_audit_logs_actor_user_id'), 'audit_logs', ['actor_user_id'], unique=False)
    op.create_index(op.f('ix_audit_logs_tenant_id'), 'audit_logs', ['tenant_id'], unique=False)
    op.create_table('chat_sessions',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('title', sa.String(length=256), nullable=False),
    sa.Column('provider', sa.String(length=64), nullable=False),
    sa.Column('model', sa.String(length=128), nullable=False),
    sa.Column('agent_id', sa.String(length=128), nullable=True),
    sa.Column('page_context_json', sa.Text(), nullable=True),
    sa.Column('adk_user_id', sa.String(length=64), nullable=False),
    sa.Column('thinking_enabled', sa.Boolean(), nullable=False),
    sa.Column('web_search_enabled', sa.Boolean(), nullable=False),
    sa.Column('pinned', sa.Boolean(), nullable=False),
    sa.Column('archived', sa.Boolean(), nullable=False),
    sa.Column('owner_user_id', sa.Integer(), nullable=True),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_chat_sessions_owner_user_id'), 'chat_sessions', ['owner_user_id'], unique=False)
    op.create_index(op.f('ix_chat_sessions_tenant_id'), 'chat_sessions', ['tenant_id'], unique=False)
    op.create_table('knowledge_sources',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('location', sa.String(length=2048), nullable=False),
    sa.Column('branch', sa.String(length=128), nullable=False),
    sa.Column('path_prefix', sa.String(length=512), nullable=False),
    sa.Column('knowledge_path', sa.String(length=512), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('sync_status', sa.String(length=16), nullable=False),
    sa.Column('last_error', sa.Text(), nullable=False),
    sa.Column('last_synced_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('last_duration_ms', sa.Integer(), nullable=True),
    sa.Column('etag', sa.String(length=256), nullable=False),
    sa.Column('last_modified', sa.String(length=128), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'name', name='uq_knowledgesource_tenant_name')
    )
    op.create_index(op.f('ix_knowledge_sources_tenant_id'), 'knowledge_sources', ['tenant_id'], unique=False)
    op.create_table('llm_providers',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('provider_id', sa.String(length=64), nullable=False),
    sa.Column('label', sa.String(length=128), nullable=False),
    sa.Column('base_url', sa.String(length=512), nullable=False),
    sa.Column('api_key', sa.Text(), nullable=False),
    sa.Column('models', sa.Text(), nullable=False),
    sa.Column('default_model', sa.String(length=128), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('model_prefix', sa.String(length=64), nullable=False),
    sa.Column('extra_body_json', sa.Text(), nullable=False),
    sa.Column('tls_insecure', sa.Boolean(), nullable=False),
    sa.Column('model_prices_json', sa.Text(), nullable=True),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'provider_id', name='uq_llmprovider_tenant_provider_id')
    )
    op.create_index(op.f('ix_llm_providers_tenant_id'), 'llm_providers', ['tenant_id'], unique=False)
    op.create_table('mcp_servers',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('transport', sa.String(length=32), nullable=False),
    sa.Column('endpoint', sa.String(length=1024), nullable=False),
    sa.Column('command', sa.String(length=1024), nullable=False),
    sa.Column('args_json', sa.Text(), nullable=False),
    sa.Column('cwd', sa.String(length=1024), nullable=False),
    sa.Column('env_json', sa.Text(), nullable=False),
    sa.Column('credential', sa.String(length=256), nullable=False),
    sa.Column('header_template_json', sa.Text(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('last_error', sa.Text(), nullable=False),
    sa.Column('tools_cache_json', sa.Text(), nullable=False),
    sa.Column('resources_cache_json', sa.Text(), server_default='[]', nullable=False),
    sa.Column('prompts_cache_json', sa.Text(), server_default='[]', nullable=False),
    sa.Column('resource_templates_cache_json', sa.Text(), server_default='[]', nullable=False),
    sa.Column('last_probed_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('embedding_sync_status', sa.String(length=32), nullable=False),
    sa.Column('embedding_sync_count', sa.Integer(), nullable=False),
    sa.Column('embedding_sync_error', sa.Text(), nullable=False),
    sa.Column('embedding_synced_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'name', name='uq_mcpserver_tenant_name')
    )
    op.create_index(op.f('ix_mcp_servers_tenant_id'), 'mcp_servers', ['tenant_id'], unique=False)
    op.create_table('memory_items',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('scope_agent_id', sa.String(length=128), nullable=True),
    sa.Column('source_session_id', sa.String(length=36), nullable=True),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_memory_items_scope_agent_id'), 'memory_items', ['scope_agent_id'], unique=False)
    op.create_index(op.f('ix_memory_items_tenant_id'), 'memory_items', ['tenant_id'], unique=False)
    op.create_table('observation_tool_calls',
    sa.Column('id', sa.String(length=64), nullable=False),
    sa.Column('trace_id', sa.String(length=64), nullable=False),
    sa.Column('tool_call_id', sa.String(length=128), nullable=False),
    sa.Column('name', sa.String(length=256), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('detail', sa.String(length=256), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('duration_ms', sa.Integer(), nullable=True),
    sa.Column('input_chars', sa.Integer(), nullable=False),
    sa.Column('result_chars', sa.Integer(), nullable=False),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('started_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_observation_tool_calls_kind'), 'observation_tool_calls', ['kind'], unique=False)
    op.create_index(op.f('ix_observation_tool_calls_tenant_id'), 'observation_tool_calls', ['tenant_id'], unique=False)
    op.create_index(op.f('ix_observation_tool_calls_tool_call_id'), 'observation_tool_calls', ['tool_call_id'], unique=False)
    op.create_index(op.f('ix_observation_tool_calls_trace_id'), 'observation_tool_calls', ['trace_id'], unique=False)
    op.create_table('observation_turns',
    sa.Column('id', sa.String(length=64), nullable=False),
    sa.Column('session_id', sa.String(length=64), nullable=False),
    sa.Column('agent_id', sa.String(length=128), nullable=False),
    sa.Column('provider', sa.String(length=64), nullable=False),
    sa.Column('model', sa.String(length=128), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('request_id', sa.String(length=64), nullable=False),
    sa.Column('channel', sa.String(length=128), server_default='', nullable=False),
    sa.Column('input_summary', sa.Text(), nullable=False),
    sa.Column('error_message', sa.Text(), nullable=True),
    sa.Column('prompt_tokens', sa.Integer(), nullable=True),
    sa.Column('completion_tokens', sa.Integer(), nullable=True),
    sa.Column('total_tokens', sa.Integer(), nullable=True),
    sa.Column('duration_ms', sa.Integer(), nullable=True),
    sa.Column('first_token_ms', sa.Integer(), nullable=True),
    sa.Column('tool_call_count', sa.Integer(), nullable=False),
    sa.Column('skill_call_count', sa.Integer(), nullable=False),
    sa.Column('started_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('ended_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_observation_turns_agent_id'), 'observation_turns', ['agent_id'], unique=False)
    op.create_index(op.f('ix_observation_turns_session_id'), 'observation_turns', ['session_id'], unique=False)
    op.create_index(op.f('ix_observation_turns_started_at'), 'observation_turns', ['started_at'], unique=False)
    op.create_index(op.f('ix_observation_turns_status'), 'observation_turns', ['status'], unique=False)
    op.create_index(op.f('ix_observation_turns_tenant_id'), 'observation_turns', ['tenant_id'], unique=False)
    op.create_table('published_channels',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('agent_id', sa.String(length=128), nullable=False),
    sa.Column('provider', sa.String(length=64), nullable=False),
    sa.Column('model', sa.String(length=128), nullable=False),
    sa.Column('key_hash', sa.String(length=128), nullable=False),
    sa.Column('key_prefix', sa.String(length=32), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=True),
    sa.Column('expires_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('key_hash'),
    sa.UniqueConstraint('tenant_id', 'name', name='uq_publishedchannel_tenant_name')
    )
    op.create_index(op.f('ix_published_channels_tenant_id'), 'published_channels', ['tenant_id'], unique=False)
    op.create_table('sandbox_executions',
    sa.Column('id', sa.String(length=64), nullable=False),
    sa.Column('source', sa.String(length=16), nullable=False),
    sa.Column('source_ref', sa.String(length=128), nullable=False),
    sa.Column('session_id', sa.String(length=64), nullable=False),
    sa.Column('workflow_run_id', sa.String(length=64), nullable=False),
    sa.Column('language', sa.String(length=16), nullable=False),
    sa.Column('image', sa.String(length=256), nullable=False),
    sa.Column('network_enabled', sa.Boolean(), nullable=False),
    sa.Column('code', sa.Text(), nullable=False),
    sa.Column('stdout', sa.Text(), nullable=False),
    sa.Column('stderr', sa.Text(), nullable=False),
    sa.Column('exit_code', sa.Integer(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('duration_ms', sa.Integer(), nullable=False),
    sa.Column('started_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('finished_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_sandbox_executions_session_id'), 'sandbox_executions', ['session_id'], unique=False)
    op.create_index(op.f('ix_sandbox_executions_source'), 'sandbox_executions', ['source'], unique=False)
    op.create_index(op.f('ix_sandbox_executions_started_at'), 'sandbox_executions', ['started_at'], unique=False)
    op.create_index(op.f('ix_sandbox_executions_status'), 'sandbox_executions', ['status'], unique=False)
    op.create_index(op.f('ix_sandbox_executions_tenant_id'), 'sandbox_executions', ['tenant_id'], unique=False)
    op.create_index(op.f('ix_sandbox_executions_workflow_run_id'), 'sandbox_executions', ['workflow_run_id'], unique=False)
    op.create_table('secret_credentials',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('cred_type', sa.String(length=64), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('field_keys_json', sa.Text(), nullable=False),
    sa.Column('fields_ciphertext', sa.Text(), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'name', name='uq_secretcredential_tenant_name')
    )
    op.create_index(op.f('ix_secret_credentials_tenant_id'), 'secret_credentials', ['tenant_id'], unique=False)
    op.create_table('user_agents',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('display_name', sa.String(length=128), server_default='', nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('when_to_use', sa.Text(), nullable=False),
    sa.Column('system_prompt', sa.Text(), nullable=False),
    sa.Column('critical_reminder', sa.Text(), nullable=False),
    sa.Column('allowed_tools_json', sa.Text(), nullable=False),
    sa.Column('disallowed_tools_json', sa.Text(), nullable=False),
    sa.Column('permission_mode', sa.String(length=64), nullable=False),
    sa.Column('model', sa.String(length=256), nullable=False),
    sa.Column('max_turns', sa.Integer(), nullable=False),
    sa.Column('max_tool_result_chars', sa.Integer(), nullable=True),
    sa.Column('context_compaction_threshold', sa.Integer(), nullable=True),
    sa.Column('output_format', sa.String(length=32), server_default='free', nullable=False),
    sa.Column('knowledge_scope_json', sa.Text(), server_default='{"paths": [], "doc_ids": []}', nullable=False),
    sa.Column('skills_json', sa.Text(), server_default='[]', nullable=False),
    sa.Column('builtin_tools_json', sa.Text(), server_default='[]', nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'name', name='uq_useragent_tenant_name')
    )
    op.create_index(op.f('ix_user_agents_tenant_id'), 'user_agents', ['tenant_id'], unique=False)
    op.create_table('user_skills',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('key', sa.String(length=64), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('preapproved_tools', sa.String(length=1024), server_default='', nullable=False),
    sa.Column('risk', sa.String(length=16), nullable=False),
    sa.Column('skill_group', sa.String(length=32), server_default='other', nullable=False),
    sa.Column('origin', sa.String(length=16), server_default='created', nullable=False),
    sa.Column('instructions', sa.Text(), nullable=False),
    sa.Column('metadata_json', sa.Text(), server_default='{}', nullable=False),
    sa.Column('references_json', sa.Text(), server_default='[]', nullable=False),
    sa.Column('assets_json', sa.Text(), server_default='[]', nullable=False),
    sa.Column('scripts_json', sa.Text(), server_default='[]', nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'key', name='uq_userskill_tenant_key')
    )
    op.create_index(op.f('ix_user_skills_tenant_id'), 'user_skills', ['tenant_id'], unique=False)
    op.create_table('users',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('email', sa.String(length=256), nullable=False),
    sa.Column('display_name', sa.String(length=128), nullable=False),
    sa.Column('password_hash', sa.Text(), nullable=False),
    sa.Column('role', sa.String(length=32), nullable=False),
    sa.Column('is_platform_admin', sa.Boolean(), server_default='0', nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('email')
    )
    op.create_index(op.f('ix_users_tenant_id'), 'users', ['tenant_id'], unique=False)
    op.create_table('workflows',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('description', sa.Text(), nullable=False),
    sa.Column('definition_json', sa.Text(), nullable=False),
    sa.Column('published_definition_json', sa.Text(), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('version', sa.Integer(), nullable=False),
    sa.Column('published_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('validation_error', sa.Text(), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'name', name='uq_workflow_tenant_name')
    )
    op.create_index(op.f('ix_workflows_tenant_id'), 'workflows', ['tenant_id'], unique=False)
    op.create_table('api_tokens',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('user_id', sa.Integer(), nullable=False),
    sa.Column('token_hash', sa.String(length=128), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', AwareDateTime(timezone=True), nullable=True),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('token_hash')
    )
    op.create_index(op.f('ix_api_tokens_user_id'), 'api_tokens', ['user_id'], unique=False)
    op.create_table('artifacts',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=True),
    sa.Column('tool_call_id', sa.String(length=128), nullable=False),
    sa.Column('message_id', sa.String(length=128), nullable=False),
    sa.Column('seq', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('title', sa.String(length=256), nullable=False),
    sa.Column('mime', sa.String(length=128), nullable=False),
    sa.Column('payload_json', sa.Text(), nullable=False),
    sa.Column('data_bytes', sa.LargeBinary(), nullable=True),
    sa.Column('file_name', sa.String(length=256), nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_artifacts_message_id'), 'artifacts', ['message_id'], unique=False)
    op.create_index(op.f('ix_artifacts_session_id'), 'artifacts', ['session_id'], unique=False)
    op.create_index(op.f('ix_artifacts_tenant_id'), 'artifacts', ['tenant_id'], unique=False)
    op.create_index(op.f('ix_artifacts_tool_call_id'), 'artifacts', ['tool_call_id'], unique=False)
    op.create_table('chat_attachments',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('name', sa.String(length=256), nullable=False),
    sa.Column('mime_type', sa.String(length=64), nullable=False),
    sa.Column('size', sa.Integer(), nullable=False),
    sa.Column('data_url', sa.Text(), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_chat_attachments_session_id'), 'chat_attachments', ['session_id'], unique=False)
    op.create_index(op.f('ix_chat_attachments_tenant_id'), 'chat_attachments', ['tenant_id'], unique=False)
    op.create_table('chat_messages',
    sa.Column('id', sa.String(length=128), nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('role', sa.String(length=32), nullable=False),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('content', sa.Text(), nullable=True),
    sa.Column('tool_call_json', sa.Text(), nullable=True),
    sa.Column('attachments_json', sa.Text(), nullable=True),
    sa.Column('stats_json', sa.Text(), nullable=True),
    sa.Column('sources_json', sa.Text(), nullable=True),
    sa.Column('interrupted', sa.Boolean(), nullable=False),
    sa.Column('seq', sa.Integer(), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_chat_messages_session_created', 'chat_messages', ['session_id', 'created_at'], unique=False)
    op.create_index('ix_chat_messages_session_seq', 'chat_messages', ['session_id', 'seq'], unique=False)
    op.create_index(op.f('ix_chat_messages_tenant_id'), 'chat_messages', ['tenant_id'], unique=False)
    op.create_table('collaboration_members',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('parent_session_id', sa.String(length=36), nullable=False),
    sa.Column('member_session_id', sa.String(length=36), nullable=True),
    sa.Column('role', sa.String(length=128), nullable=False),
    sa.Column('task', sa.Text(), nullable=False),
    sa.Column('dispatch_id', sa.String(length=36), server_default='', nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('result', sa.Text(), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('stop_reason', sa.String(length=32), nullable=True),
    sa.Column('pending_instruction', sa.Text(), nullable=True),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['member_session_id'], ['chat_sessions.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['parent_session_id'], ['chat_sessions.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_collab_members_dispatch', 'collaboration_members', ['dispatch_id', 'status'], unique=False)
    op.create_index('ix_collab_members_parent', 'collaboration_members', ['parent_session_id', 'created_at'], unique=False)
    op.create_index(op.f('ix_collaboration_members_tenant_id'), 'collaboration_members', ['tenant_id'], unique=False)
    op.create_table('knowledge_docs',
    sa.Column('id', sa.String(length=36), nullable=False),
    sa.Column('source_type', sa.String(length=32), nullable=False),
    sa.Column('title', sa.String(length=512), nullable=False),
    sa.Column('title_en', sa.String(length=512), nullable=True),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('path', sa.String(length=1024), nullable=False),
    sa.Column('url', sa.String(length=2048), nullable=True),
    sa.Column('tags', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('source_filename', sa.String(length=512), nullable=True),
    sa.Column('source_mime', sa.String(length=128), nullable=True),
    sa.Column('source_bytes', sa.Integer(), nullable=True),
    sa.Column('source_data', sa.LargeBinary(), nullable=True),
    sa.Column('hit_count', sa.Integer(), server_default=sa.text('0'), nullable=False),
    sa.Column('last_hit_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('external_source_id', sa.String(length=36), nullable=True),
    sa.Column('external_key', sa.String(length=1024), nullable=True),
    sa.Column('external_hash', sa.String(length=64), nullable=True),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['external_source_id'], ['knowledge_sources.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_knowledge_docs_external_source_id'), 'knowledge_docs', ['external_source_id'], unique=False)
    op.create_index(op.f('ix_knowledge_docs_tenant_id'), 'knowledge_docs', ['tenant_id'], unique=False)
    op.create_table('mcp_oauth_states',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('state', sa.String(length=64), nullable=False),
    sa.Column('server_id', sa.Integer(), nullable=False),
    sa.Column('code_verifier', sa.String(length=128), nullable=False),
    sa.Column('expires_at', AwareDateTime(timezone=True), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['server_id'], ['mcp_servers.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('state')
    )
    op.create_index(op.f('ix_mcp_oauth_states_server_id'), 'mcp_oauth_states', ['server_id'], unique=False)
    op.create_index(op.f('ix_mcp_oauth_states_tenant_id'), 'mcp_oauth_states', ['tenant_id'], unique=False)
    op.create_table('mcp_oauth_tokens',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('server_id', sa.Integer(), nullable=False),
    sa.Column('payload_ciphertext', sa.Text(), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['server_id'], ['mcp_servers.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('server_id')
    )
    op.create_index(op.f('ix_mcp_oauth_tokens_tenant_id'), 'mcp_oauth_tokens', ['tenant_id'], unique=False)
    op.create_table('mcp_tool_embeddings',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('server_id', sa.Integer(), nullable=False),
    sa.Column('tool_name', sa.String(length=256), nullable=False),
    sa.Column('search_text', sa.Text(), nullable=False),
    sa.Column('content_hash', sa.String(length=64), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['server_id'], ['mcp_servers.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('server_id', 'tool_name', name='uq_mcp_tool_embeddings_server_tool')
    )
    op.create_index(op.f('ix_mcp_tool_embeddings_content_hash'), 'mcp_tool_embeddings', ['content_hash'], unique=False)
    op.create_index(op.f('ix_mcp_tool_embeddings_server_id'), 'mcp_tool_embeddings', ['server_id'], unique=False)
    op.create_index(op.f('ix_mcp_tool_embeddings_tenant_id'), 'mcp_tool_embeddings', ['tenant_id'], unique=False)
    op.create_table('plan_items',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('seq', sa.Integer(), nullable=False),
    sa.Column('item_key', sa.String(length=64), nullable=False),
    sa.Column('title', sa.String(length=512), nullable=False),
    sa.Column('executor', sa.String(length=128), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('result', sa.Text(), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_plan_items_session_key', 'plan_items', ['session_id', 'item_key'], unique=False)
    op.create_index('ix_plan_items_session_seq', 'plan_items', ['session_id', 'seq'], unique=False)
    op.create_index(op.f('ix_plan_items_tenant_id'), 'plan_items', ['tenant_id'], unique=False)
    op.create_table('share_tokens',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('session_id', sa.String(length=36), nullable=False),
    sa.Column('token_hash', sa.String(length=128), nullable=False),
    sa.Column('created_by', sa.Integer(), nullable=False),
    sa.Column('expires_at', AwareDateTime(timezone=True), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['session_id'], ['chat_sessions.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('token_hash')
    )
    op.create_index(op.f('ix_share_tokens_session_id'), 'share_tokens', ['session_id'], unique=False)
    op.create_index(op.f('ix_share_tokens_tenant_id'), 'share_tokens', ['tenant_id'], unique=False)
    op.create_table('trigger_rules',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('name', sa.String(length=128), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('cron_expr', sa.String(length=64), nullable=False),
    sa.Column('target_kind', sa.String(length=16), nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=True),
    sa.Column('agent_id', sa.String(length=128), nullable=True),
    sa.Column('prompt', sa.Text(), nullable=False),
    sa.Column('values_json', sa.Text(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('max_retries', sa.Integer(), nullable=False),
    sa.Column('webhook_token_hash', sa.String(length=128), nullable=False),
    sa.Column('next_fire_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('last_fired_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('created_by', sa.Integer(), nullable=True),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('tenant_id', 'name', name='uq_triggerrule_tenant_name')
    )
    op.create_index(op.f('ix_trigger_rules_tenant_id'), 'trigger_rules', ['tenant_id'], unique=False)
    op.create_table('workflow_runs',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('workflow_id', sa.Integer(), nullable=False),
    sa.Column('run_uid', sa.String(length=64), nullable=False),
    sa.Column('definition_json', sa.Text(), nullable=False),
    sa.Column('workflow_version', sa.Integer(), nullable=False),
    sa.Column('workflow_status', sa.String(length=16), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('trigger', sa.String(length=32), nullable=False),
    sa.Column('triggered_by', sa.String(length=128), nullable=False),
    sa.Column('input_json', sa.Text(), nullable=False),
    sa.Column('output_json', sa.Text(), nullable=False),
    sa.Column('error', sa.Text(), nullable=False),
    sa.Column('duration_ms', sa.Integer(), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('finished_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['workflow_id'], ['workflows.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_workflow_runs_run_uid'), 'workflow_runs', ['run_uid'], unique=True)
    op.create_index(op.f('ix_workflow_runs_tenant_id'), 'workflow_runs', ['tenant_id'], unique=False)
    op.create_index(op.f('ix_workflow_runs_workflow_id'), 'workflow_runs', ['workflow_id'], unique=False)
    op.create_table('knowledge_chunks',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('doc_id', sa.String(length=36), nullable=False),
    sa.Column('chunk_index', sa.Integer(), nullable=False),
    sa.Column('content', sa.Text(), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['doc_id'], ['knowledge_docs.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_knowledge_chunks_doc_id'), 'knowledge_chunks', ['doc_id'], unique=False)
    op.create_index(op.f('ix_knowledge_chunks_tenant_id'), 'knowledge_chunks', ['tenant_id'], unique=False)
    op.create_table('trigger_runs',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('trigger_id', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('attempt', sa.Integer(), nullable=False),
    sa.Column('error', sa.Text(), nullable=False),
    sa.Column('ref_id', sa.String(length=128), nullable=False),
    sa.Column('started_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('finished_at', AwareDateTime(timezone=True), nullable=True),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['trigger_id'], ['trigger_rules.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_trigger_runs_tenant_id'), 'trigger_runs', ['tenant_id'], unique=False)
    op.create_index(op.f('ix_trigger_runs_trigger_id'), 'trigger_runs', ['trigger_id'], unique=False)
    op.create_table('workflow_node_runs',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('run_id', sa.Integer(), nullable=False),
    sa.Column('node_id', sa.String(length=128), nullable=False),
    sa.Column('node_kind', sa.String(length=32), nullable=False),
    sa.Column('attempt', sa.Integer(), nullable=False),
    sa.Column('status', sa.String(length=32), nullable=False),
    sa.Column('input_json', sa.Text(), nullable=False),
    sa.Column('output_json', sa.Text(), nullable=False),
    sa.Column('error', sa.Text(), nullable=False),
    sa.Column('duration_ms', sa.Integer(), nullable=False),
    sa.Column('route', sa.String(length=64), nullable=False),
    sa.Column('created_at', AwareDateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('tenant_id', sa.Integer(), server_default='1', nullable=False),
    sa.ForeignKeyConstraint(['run_id'], ['workflow_runs.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index(op.f('ix_workflow_node_runs_run_id'), 'workflow_node_runs', ['run_id'], unique=False)
    op.create_index(op.f('ix_workflow_node_runs_tenant_id'), 'workflow_node_runs', ['tenant_id'], unique=False)
    # ### end Alembic commands ###


def downgrade() -> None:
    """Downgrade schema."""
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index(op.f('ix_workflow_node_runs_tenant_id'), table_name='workflow_node_runs')
    op.drop_index(op.f('ix_workflow_node_runs_run_id'), table_name='workflow_node_runs')
    op.drop_table('workflow_node_runs')
    op.drop_index(op.f('ix_trigger_runs_trigger_id'), table_name='trigger_runs')
    op.drop_index(op.f('ix_trigger_runs_tenant_id'), table_name='trigger_runs')
    op.drop_table('trigger_runs')
    op.drop_index(op.f('ix_knowledge_chunks_tenant_id'), table_name='knowledge_chunks')
    op.drop_index(op.f('ix_knowledge_chunks_doc_id'), table_name='knowledge_chunks')
    op.drop_table('knowledge_chunks')
    op.drop_index(op.f('ix_workflow_runs_workflow_id'), table_name='workflow_runs')
    op.drop_index(op.f('ix_workflow_runs_tenant_id'), table_name='workflow_runs')
    op.drop_index(op.f('ix_workflow_runs_run_uid'), table_name='workflow_runs')
    op.drop_table('workflow_runs')
    op.drop_index(op.f('ix_trigger_rules_tenant_id'), table_name='trigger_rules')
    op.drop_table('trigger_rules')
    op.drop_index(op.f('ix_share_tokens_tenant_id'), table_name='share_tokens')
    op.drop_index(op.f('ix_share_tokens_session_id'), table_name='share_tokens')
    op.drop_table('share_tokens')
    op.drop_index(op.f('ix_plan_items_tenant_id'), table_name='plan_items')
    op.drop_index('ix_plan_items_session_seq', table_name='plan_items')
    op.drop_index('ix_plan_items_session_key', table_name='plan_items')
    op.drop_table('plan_items')
    op.drop_index(op.f('ix_mcp_tool_embeddings_tenant_id'), table_name='mcp_tool_embeddings')
    op.drop_index(op.f('ix_mcp_tool_embeddings_server_id'), table_name='mcp_tool_embeddings')
    op.drop_index(op.f('ix_mcp_tool_embeddings_content_hash'), table_name='mcp_tool_embeddings')
    op.drop_table('mcp_tool_embeddings')
    op.drop_index(op.f('ix_mcp_oauth_tokens_tenant_id'), table_name='mcp_oauth_tokens')
    op.drop_table('mcp_oauth_tokens')
    op.drop_index(op.f('ix_mcp_oauth_states_tenant_id'), table_name='mcp_oauth_states')
    op.drop_index(op.f('ix_mcp_oauth_states_server_id'), table_name='mcp_oauth_states')
    op.drop_table('mcp_oauth_states')
    op.drop_index(op.f('ix_knowledge_docs_tenant_id'), table_name='knowledge_docs')
    op.drop_index(op.f('ix_knowledge_docs_external_source_id'), table_name='knowledge_docs')
    op.drop_table('knowledge_docs')
    op.drop_index(op.f('ix_collaboration_members_tenant_id'), table_name='collaboration_members')
    op.drop_index('ix_collab_members_parent', table_name='collaboration_members')
    op.drop_index('ix_collab_members_dispatch', table_name='collaboration_members')
    op.drop_table('collaboration_members')
    op.drop_index(op.f('ix_chat_messages_tenant_id'), table_name='chat_messages')
    op.drop_index('ix_chat_messages_session_seq', table_name='chat_messages')
    op.drop_index('ix_chat_messages_session_created', table_name='chat_messages')
    op.drop_table('chat_messages')
    op.drop_index(op.f('ix_chat_attachments_tenant_id'), table_name='chat_attachments')
    op.drop_index(op.f('ix_chat_attachments_session_id'), table_name='chat_attachments')
    op.drop_table('chat_attachments')
    op.drop_index(op.f('ix_artifacts_tool_call_id'), table_name='artifacts')
    op.drop_index(op.f('ix_artifacts_tenant_id'), table_name='artifacts')
    op.drop_index(op.f('ix_artifacts_session_id'), table_name='artifacts')
    op.drop_index(op.f('ix_artifacts_message_id'), table_name='artifacts')
    op.drop_table('artifacts')
    op.drop_index(op.f('ix_api_tokens_user_id'), table_name='api_tokens')
    op.drop_table('api_tokens')
    op.drop_index(op.f('ix_workflows_tenant_id'), table_name='workflows')
    op.drop_table('workflows')
    op.drop_index(op.f('ix_users_tenant_id'), table_name='users')
    op.drop_table('users')
    op.drop_index(op.f('ix_user_skills_tenant_id'), table_name='user_skills')
    op.drop_table('user_skills')
    op.drop_index(op.f('ix_user_agents_tenant_id'), table_name='user_agents')
    op.drop_table('user_agents')
    op.drop_index(op.f('ix_secret_credentials_tenant_id'), table_name='secret_credentials')
    op.drop_table('secret_credentials')
    op.drop_index(op.f('ix_sandbox_executions_workflow_run_id'), table_name='sandbox_executions')
    op.drop_index(op.f('ix_sandbox_executions_tenant_id'), table_name='sandbox_executions')
    op.drop_index(op.f('ix_sandbox_executions_status'), table_name='sandbox_executions')
    op.drop_index(op.f('ix_sandbox_executions_started_at'), table_name='sandbox_executions')
    op.drop_index(op.f('ix_sandbox_executions_source'), table_name='sandbox_executions')
    op.drop_index(op.f('ix_sandbox_executions_session_id'), table_name='sandbox_executions')
    op.drop_table('sandbox_executions')
    op.drop_index(op.f('ix_published_channels_tenant_id'), table_name='published_channels')
    op.drop_table('published_channels')
    op.drop_index(op.f('ix_observation_turns_tenant_id'), table_name='observation_turns')
    op.drop_index(op.f('ix_observation_turns_status'), table_name='observation_turns')
    op.drop_index(op.f('ix_observation_turns_started_at'), table_name='observation_turns')
    op.drop_index(op.f('ix_observation_turns_session_id'), table_name='observation_turns')
    op.drop_index(op.f('ix_observation_turns_agent_id'), table_name='observation_turns')
    op.drop_table('observation_turns')
    op.drop_index(op.f('ix_observation_tool_calls_trace_id'), table_name='observation_tool_calls')
    op.drop_index(op.f('ix_observation_tool_calls_tool_call_id'), table_name='observation_tool_calls')
    op.drop_index(op.f('ix_observation_tool_calls_tenant_id'), table_name='observation_tool_calls')
    op.drop_index(op.f('ix_observation_tool_calls_kind'), table_name='observation_tool_calls')
    op.drop_table('observation_tool_calls')
    op.drop_index(op.f('ix_memory_items_tenant_id'), table_name='memory_items')
    op.drop_index(op.f('ix_memory_items_scope_agent_id'), table_name='memory_items')
    op.drop_table('memory_items')
    op.drop_index(op.f('ix_mcp_servers_tenant_id'), table_name='mcp_servers')
    op.drop_table('mcp_servers')
    op.drop_index(op.f('ix_llm_providers_tenant_id'), table_name='llm_providers')
    op.drop_table('llm_providers')
    op.drop_index(op.f('ix_knowledge_sources_tenant_id'), table_name='knowledge_sources')
    op.drop_table('knowledge_sources')
    op.drop_index(op.f('ix_chat_sessions_tenant_id'), table_name='chat_sessions')
    op.drop_index(op.f('ix_chat_sessions_owner_user_id'), table_name='chat_sessions')
    op.drop_table('chat_sessions')
    op.drop_index(op.f('ix_audit_logs_tenant_id'), table_name='audit_logs')
    op.drop_index(op.f('ix_audit_logs_actor_user_id'), table_name='audit_logs')
    op.drop_index(op.f('ix_audit_logs_action'), table_name='audit_logs')
    op.drop_table('audit_logs')
    op.drop_index(op.f('ix_approvals_tenant_id'), table_name='approvals')
    op.drop_index(op.f('ix_approvals_session_id'), table_name='approvals')
    op.drop_table('approvals')
    op.drop_index(op.f('ix_app_settings_tenant_id'), table_name='app_settings')
    op.drop_table('app_settings')
    op.drop_index(op.f('ix_tenants_slug'), table_name='tenants')
    op.drop_table('tenants')
    op.drop_table('approval_rules')
    # ### end Alembic commands ###
