import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from coding_worker_v2.agent.kmco_local_mcp import LocalOwnerRegistry
from coding_worker_v2.agent.tools import ToolError


class Registry:
    def __init__(self):
        self.calls = []

    def command_contract(self):
        return {'commands': [{'name': 'kmco.inspect', 'permission': 'read', 'required_permissions': []}]}

    def validate_arguments(self, name, args):
        if set(args) != {'operation_id'}:
            raise ToolError('TOOL_ARGS_INVALID')

    def call(self, name, args, ctx, *, mcp=False):
        self.calls.append((name, args, ctx, mcp))
        if name != 'kmco.inspect' or not ctx.get('tool_bindings'):
            raise ToolError('MCP_TOOL_SCOPE_DENIED')
        from coding_worker_v2.agent.capabilities import authorized
        if not authorized(self.command_contract()['commands'][0], ctx, args):
            raise ToolError('MCP_TOOL_SCOPE_DENIED')
        return {'operation_id': args['operation_id']}


class LocalOwnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.config = root / 'owner.json'
        self.config.write_text('{}')
        self.ctx = {'account_id': 'posix:1002', 'mission_id': 'mission', 'task_id': 'task',
                    'workspace': str(root), 'owner_node': 'ubuntu-usb',
                    'store': SimpleNamespace(base=root / 'queue')}
        self.reg = Registry()
        self.proxy = LocalOwnerRegistry(self.config, self.ctx, self.reg)
        self.addCleanup(patch.stopall)
        self.owner = patch('coding_worker_v2.agent.kmco_local_mcp.load_owner_runtime',
                           return_value=(dict(self.ctx), self.reg)).start()
        patch('coding_worker_v2.agent.kmco_local_mcp.os.getuid', return_value=1002).start()
        patch('coding_worker_v2.agent.kmco_local_mcp.current_base_commit', return_value='a' * 40).start()
        patch('coding_worker_v2.agent.memory.current_base_commit', return_value='a' * 40).start()

    def test_read_uses_original_mcp_authorization_and_exact_arguments(self):
        result = self.proxy.call('kmco.inspect', {'operation_id': 'P01-M01'}, dict(self.ctx), mcp=True)
        self.assertEqual(result['operation_id'], 'P01-M01')
        self.assertTrue(self.reg.calls[-1][3])
        scoped = self.reg.calls[-1][2]
        self.assertTrue(scoped['read_only'])
        self.assertEqual(scoped['tool_bindings']['kmco.inspect']['arguments'], {'operation_id': 'P01-M01'})
        self.assertNotIn('command_auth', self.ctx)

    def test_write_keeps_original_denial(self):
        with self.assertRaisesRegex(ToolError, 'MCP_TOOL_SCOPE_DENIED'):
            self.proxy.call('kmcp.circuit.submit', {'manifest': {}}, dict(self.ctx), mcp=True)
        self.owner.assert_not_called()

    def test_config_scope_change_denied_before_handler(self):
        self.owner.return_value = ({**self.ctx, 'mission_id': 'other'}, self.reg)
        with self.assertRaisesRegex(ToolError, 'LOCAL_OWNER_SCOPE_CHANGED'):
            self.proxy.call('kmco.inspect', {'operation_id': 'P01-M01'}, dict(self.ctx), mcp=True)
        self.assertEqual(self.reg.calls, [])

    def test_revoked_owner_denied(self):
        self.owner.side_effect = ToolError('SSH_NATIVE_OWNER_IDENTITY_REQUIRED')
        with self.assertRaisesRegex(ToolError, 'SSH_NATIVE_OWNER_IDENTITY_REQUIRED'):
            self.proxy.call('kmco.inspect', {'operation_id': 'P01-M01'}, dict(self.ctx), mcp=True)
        self.assertEqual(self.reg.calls, [])

    def test_malformed_arguments_do_not_reach_handler(self):
        with self.assertRaisesRegex(ToolError, 'TOOL_ARGS_INVALID'):
            self.proxy.call('kmco.inspect', {'operation_id': 'P01-M01', 'authenticated': True}, dict(self.ctx), mcp=True)
        self.assertEqual(self.reg.calls, [])

    def test_root_is_not_local_owner(self):
        patch('coding_worker_v2.agent.kmco_local_mcp.os.getuid', return_value=0).start()
        with self.assertRaisesRegex(ToolError, 'SSH_NATIVE_OWNER_IDENTITY_REQUIRED'):
            self.proxy.call('kmco.inspect', {'operation_id': 'P01-M01'}, dict(self.ctx), mcp=True)


    def test_host_acceptance_codex_registration_requires_explicit_opt_in(self):
        import importlib.util
        root = Path(__file__).resolve().parents[3]
        source = root / 'scripts/host/accept-kmco-local-call.py'
        spec = importlib.util.spec_from_file_location('kmco_host_acceptance', source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertFalse(module.codex_registration_requested(None))
        self.assertFalse(module.codex_registration_requested(''))
        self.assertFalse(module.codex_registration_requested('0'))
        self.assertFalse(module.codex_registration_requested('true'))
        self.assertTrue(module.codex_registration_requested('1'))



class OwnerDiagnosticTests(unittest.TestCase):
    """Only the two existing read handlers, with no queue or database I/O."""

    def setUp(self):
        from coding_worker_v2.agent.native_database import NativeOwnerReadAuthority
        from coding_worker_v2.agent.tools import ToolRegistry, ToolSpec
        def replace(name, **kwargs):
            obj = patch('coding_worker_v2.agent.' + name, **kwargs)
            self.addCleanup(obj.stop)
            return obj.start()
        replace('kmco_local_mcp.os.getuid', return_value=1002)
        replace('kmco_local_mcp.current_base_commit', return_value='a' * 40)
        replace('memory.current_base_commit', return_value='a' * 40)
        replace('tools.policy_decision', return_value={'decision':'AUTO_APPROVE'})
        replace('kmco_usage.record', return_value='NOT_CONFIGURED')
        self.calls = []
        self.reg = ToolRegistry()
        for name in ('queue_health', 'kmco.core.recall', 'receipt_read'):
            args = {'limit':'int'} if name == 'kmco.core.recall' else {}
            self.reg.register(ToolSpec(name, 'diagnostic', {}, args),
                              lambda a,c: self.calls.append(c) or {'ok':True})
        self.ctx = {'account_id':'posix:1002', 'mission_id':'mission', 'task_id':'task',
                    'owner_node':'fixture', 'workspace':str(Path(__file__).parent),
                    'store':SimpleNamespace(base=Path('/fixture/queue')),
                    'kmco_pg_service':'unit', 'evidence':[],
                    '_native_owner_read_authority':NativeOwnerReadAuthority()}
        self.fresh = dict(self.ctx, _native_owner_read_authority=NativeOwnerReadAuthority())
        self.owner = replace('kmco_local_mcp.load_owner_runtime', return_value=(self.fresh,self.reg))
        self.proxy = LocalOwnerRegistry(__file__, self.ctx, self.reg)

    def call(self, name, args=None, ctx=None):
        return self.proxy.call(name, {} if args is None else args,
                               self.ctx if ctx is None else ctx, mcp=True)

    def test_queue_uses_only_original_resource(self):
        self.assertTrue(self.call('queue_health')['ok'])
        scope = self.calls[0]
        b = scope['tool_bindings']['queue_health']
        self.assertEqual(b['resource_ref'], 'queue-store:/fixture/queue')
        self.assertFalse(b['write_authorized'])
        self.assertEqual(scope['command_auth']['permissions'], ['queue_health'])
        self.assertTrue(scope['read_only'])
        self.assertNotIn('command_auth', self.ctx)

    def test_recall_bounded_with_original_identity(self):
        for args in ({}, {'limit':1}, {'limit':20}):
            self.call('kmco.core.recall',args)
            c = self.calls[-1]
            self.assertEqual(c['tool_bindings']['kmco.core.recall']['arguments'],args)
            self.assertEqual(c['command_auth']['task_ids'],['task'])
            self.assertEqual(c['command_auth']['mission_id'],'mission')
            self.assertTrue(c['read_only'])
            self.assertIs(c['evidence'],self.ctx['evidence'])
            self.assertNotIn('tool_bindings',self.ctx)

    def test_refuse_unknown_arguments_and_invalid_bounds(self):
        for args in ({'limit':True},{'limit':0},{'limit':21},{'limit':'1'},
                     {'task_id':'other'},{'mission_id':'other'},{'service':'other'}):
            with self.assertRaises(ToolError):
                self.call('kmco.core.recall',args)
        with self.assertRaises(ToolError):
            self.call('queue_health',{'base':'/other'})
        self.assertFalse(self.calls)

    def test_foreign_context_and_explicit_denial_never_replaced(self):
        for name in ('queue_health','kmco.core.recall'):
            with self.assertRaisesRegex(ToolError, 'MCP_TOOL_SCOPE_DENIED'):
                self.call(name,ctx=dict(self.ctx))
            with patch.dict(self.ctx, {'command_auth':{}, 'tool_bindings':{}}):
                with self.assertRaisesRegex(ToolError, 'MCP_TOOL_SCOPE_DENIED'):
                    self.call(name)
        self.owner.assert_not_called()
        self.assertFalse(self.calls)

    def test_owner_revocation_and_replacement_denied(self):
        for name in ('queue_health','kmco.core.recall'):
            with patch.dict(self.ctx, {'_native_owner_read_authority':{'uid':1002}}):
                with self.assertRaises(ToolError):
                    self.call(name)
            with patch.dict(self.fresh, {'_native_owner_read_authority':None}):
                with self.assertRaises(ToolError):
                    self.call(name)
        self.assertFalse(self.calls)

    def test_mission_task_or_resource_drift_denied(self):
        for key,val in (('mission_id','other'), ('task_id','other'),
                        ('store',SimpleNamespace(base=Path('/fixture/other')))):
            with patch.dict(self.fresh,{key:val}):
                for name in ('queue_health','kmco.core.recall'):
                    with self.assertRaisesRegex(ToolError, 'LOCAL_OWNER_SCOPE_CHANGED'):
                        self.call(name)
        with patch.dict(self.fresh,{'kmco_pg_service':'other'}):
            with self.assertRaisesRegex(ToolError, 'LOCAL_OWNER_SCOPE_CHANGED'):
                self.call('kmco.core.recall')
        self.assertFalse(self.calls)

    def test_no_new_permission_or_other_tool(self):
        from dataclasses import replace
        for name in ('queue_health','kmco.core.recall'):
            spec = self.reg._specs[name]
            for changed in (replace(spec, permission='write'),
                            replace(spec, required_permissions=('other',))):
                with patch.dict(self.reg._specs,{name:changed}):
                    with self.assertRaises(ToolError):
                        self.call(name)
        with self.assertRaisesRegex(ToolError,'MCP_TOOL_SCOPE_DENIED'):
            self.call('receipt_read')
        self.assertFalse(self.calls)


if __name__ == '__main__':
    unittest.main()
