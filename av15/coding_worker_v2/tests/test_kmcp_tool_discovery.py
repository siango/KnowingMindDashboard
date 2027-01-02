"""tools/list discovery mode: advertise only callable tools when asked."""
import io
import json
import tempfile
import unittest
from pathlib import Path

from coding_worker_v2.agent import mcp_server
from coding_worker_v2.agent.circuit_cli import load_runtime
from coding_worker_v2.agent.tools import ToolError


class ToolDiscovery(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'repo' / '.git').mkdir(parents=True)
        (self.root / 'runtime').mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def load(self, **extra):
        config = {'schema': 'KMCP_RUNTIME_V1', 'node_id': 'n', 'account_id': 'a',
                  'mission_id': 'm', 'task_id': 't', 'workspace': 'repo',
                  'runtime_base': 'runtime', **extra}
        path = self.root / 'runtime.json'
        path.write_text(json.dumps(config))
        return load_runtime(path)

    def tools_list(self, ctx, provider=None):
        source = io.BytesIO(('\n'.join(json.dumps(r) for r in [
            {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}},
            {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}]) + '\n').encode())
        sink = io.StringIO()
        mcp_server.serve(ctx, source, sink, context_provider=provider)
        return json.loads(sink.getvalue().splitlines()[1])['result']

    def test_default_keeps_historical_full_list(self):
        ctx, _ = self.load()
        result = self.tools_list(ctx)
        meta = result['_meta']['kmcw/capabilities']
        self.assertEqual(len(result['tools']), 73)
        self.assertEqual(meta['discovery_mode'], 'all')
        self.assertEqual(meta['listed_count'], 73)

    def test_callable_mode_hides_tools_this_context_cannot_call(self):
        ctx, _ = self.load(tool_discovery='callable')
        result = self.tools_list(ctx)
        meta = result['_meta']['kmcw/capabilities']
        listed = {t['name'] for t in result['tools']}
        callable_rows = {row['name'] for row in meta['tools'] if row['callable']}
        self.assertEqual(listed, callable_rows)
        self.assertEqual(meta['registered_count'], 73)  # full accounting kept in _meta
        self.assertEqual(meta['discovery_mode'], 'callable')
        self.assertEqual(meta['listed_count'], len(listed))
        self.assertLess(len(listed), 73)

    def test_callable_mode_lists_nothing_when_context_binding_fails(self):
        ctx, _ = self.load(tool_discovery='callable')
        result = self.tools_list(ctx, provider=lambda base: {'not_allowed_field': 1})
        self.assertEqual(result['tools'], [])

    def test_unknown_mode_is_rejected(self):
        with self.assertRaises(ToolError) as raised:
            self.load(tool_discovery='everything')
        self.assertIn('KMCP_TOOL_DISCOVERY_INVALID', str(raised.exception))


if __name__ == '__main__':
    unittest.main()
