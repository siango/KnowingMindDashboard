"""Existing stdio MCP with bounded POSIX-owner KMCO reads; no remote grants."""
from __future__ import annotations
import argparse
import os
import time
from pathlib import Path
from .tools import ToolError
from .owner_cli import load_owner_runtime, CHANNEL, METHOD
from .memory import current_base_commit

# Only deterministic bounded reads. All writes and other tools retain original ACLs.
READ_TOOLS = frozenset({'kmco.inspect', 'kmco.plan', 'kmco.p01.evidence',
                        'kmco.p02.resume', 'kmco.p03.loop_guard', 'kmco.p04.plan'})


class LocalOwnerRegistry:
    def __init__(self, config, context, registry):
        self.config = Path(config).expanduser().resolve(strict=True)
        self.context = context
        self.registry = registry
        self._owner = context.get('_native_owner_read_authority')
        self._owner_store = context.get('store')
        self._owner_service = context.get('kmco_pg_service')

    def __getattr__(self, name):
        return getattr(self.registry, name)

    def call(self, name, arguments, ctx, *, mcp=False):
        local_read = name in ('queue_health', 'kmco.core.recall')
        if not mcp or (not local_read and name not in READ_TOOLS):
            return self.registry.call(name, arguments, ctx, mcp=mcp)
        if local_read:
            # Only the original in-process owner context. Never replace an
            # explicit grant, a denial, a delegated scope or a remote context.
            if ctx is not self.context or any(k in ctx for k in (
                    'command_auth', 'command_channels', 'tool_bindings',
                    'database_auth', 'database_bindings', '_kmcp_parent_grant')):
                return self.registry.call(name, arguments, ctx, mcp=True)
            from .native_database import NativeOwnerReadAuthority
            if (not isinstance(self._owner, NativeOwnerReadAuthority)
                    or ctx.get('_native_owner_read_authority') is not self._owner
                    or self._owner.uid != os.getuid()
                    or ctx.get('store') is not self._owner_store):
                raise ToolError('MCP_TOOL_SCOPE_DENIED')
        # Recheck kernel/config/queue/workspace ownership for every call.
        fresh, _ = load_owner_runtime(self.config)
        for key in ('account_id', 'mission_id', 'task_id', 'workspace', 'owner_node'):
            if fresh.get(key) != self.context.get(key) or ctx.get(key) != fresh.get(key):
                raise ToolError('LOCAL_OWNER_SCOPE_CHANGED')
        if fresh['store'].base != self.context['store'].base:
            raise ToolError('LOCAL_OWNER_SCOPE_CHANGED')
        if os.getuid() == 0 or fresh['account_id'] != 'posix:' + str(os.getuid()):
            raise ToolError('SSH_NATIVE_OWNER_IDENTITY_REQUIRED')
        spec = next(s for s in self.registry.command_contract()['commands'] if s['name'] == name)
        if spec['permission'] != 'read':
            raise ToolError('LOCAL_OWNER_WRITE_DENIED')
        self.registry.validate_arguments(name, arguments)
        if local_read:
            # These handlers require no additional permission or caller-supplied
            # target. A contract change must be reviewed before it is usable.
            native = fresh.get('_native_owner_read_authority')
            if (not isinstance(native, NativeOwnerReadAuthority)
                    or native.uid != self._owner.uid or spec['required_permissions']
                    or spec['side_effects'] != 'none'):
                raise ToolError('MCP_TOOL_SCOPE_DENIED')
            if name == 'kmco.core.recall':
                if (not self._owner_service or self._owner_service != fresh.get('kmco_pg_service')
                        or ctx.get('kmco_pg_service') != self._owner_service):
                    raise ToolError('LOCAL_OWNER_SCOPE_CHANGED')
                limit = arguments.get('limit', 10)
                if type(limit) is not int or not 1 <= limit <= 20:
                    raise ToolError('KMCO_CORE_LIMIT_INVALID')
        source_sha = current_base_commit(fresh['workspace'])
        permissions = sorted({name, *spec['required_permissions']})
        now = time.time()
        principal = 'posix:' + str(os.getuid())
        issuer = 'local-posix-owner:' + str(os.getuid())
        role = {'role': 'OWNER', 'permissions': permissions,
                'account_id': fresh['account_id'], 'mission_ids': [fresh['mission_id']],
                'task_ids': [fresh['task_id']]}
        binding = {'qualified': True, 'source_sha': source_sha,
                   'arguments': arguments, 'write_authorized': False,
                   **{k: fresh[k] for k in ('account_id', 'mission_id', 'task_id')}}
        scoped = {**ctx, 'read_only': True,
                  'command_auth': {'channel': CHANNEL, 'method': METHOD, 'issuer': issuer,
                      'authenticated': True, 'role': 'OWNER', 'principal_id': principal,
                      'permissions': permissions, 'account_id': fresh['account_id'],
                      'mission_id': fresh['mission_id'], 'task_ids': [fresh['task_id']],
                      'issued_at': now, 'expires_at': now + 30},
                  'command_channels': {CHANNEL: {'qualified': True, 'method': METHOD,
                      'issuer': issuer, 'principals': {principal: role}}},
                  'tool_bindings': {name: binding}}
        if local_read:
            # Use the freshly revalidated native target and the original
            # evidence list. Neither the session nor its ACL is mutated.
            scoped['source_sha'] = source_sha
            scoped['store'] = fresh['store']
            if name == 'queue_health':
                binding['resource_ref'] = 'queue-store:' + str(Path(fresh['store'].base).resolve())
            else:
                scoped['kmco_pg_service'] = self._owner_service
        # Original exact-argument, source-SHA, policy, handler and usage audit checks.
        return self.registry.call(name, arguments, scoped, mcp=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    args = parser.parse_args(argv)
    ctx, registry = load_owner_runtime(args.config)
    ctx['tool_registry'] = LocalOwnerRegistry(args.config, ctx, registry)
    from .mcp_server import serve
    return serve(ctx)


if __name__ == '__main__':
    raise SystemExit(main())
