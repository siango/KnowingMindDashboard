"""Central Registry local preflight fixtures; no GitHub or installed host calls."""
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from coding_worker_v2.agent import central_registry_context as c
from coding_worker_v2.agent import circuit_cli, ssh_cli
from coding_worker_v2.agent.tools import ToolError

REV = 'a' * 40
SOURCE = 'b' * 40
RAW = b'# fixture only\n'
BLOB = hashlib.sha1(b'blob ' + str(len(RAW)).encode() + b'\0' + RAW).hexdigest()


class CentralRegistryContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.resolver = Path(self.tmp.name) / 'resolver.py'
        self.resolver.write_bytes(RAW)
        self.args = SimpleNamespace(resolver=str(self.resolver), expected_index_sha=REV,
                                    project='KMCP-V5')
        self.receipt = {'schema': 'KEBUNATE_GITHUB_SOURCE_LOOKUP_RECEIPT_V1',
                        'status': 'SOURCE_LOOKUP_OK', 'consumer_id': 'KMCP-V5',
                        'index_commit_sha': REV, 'expected_index_sha': REV,
                        'resolved_source_sha': SOURCE, 'execution_authority': False,
                        'consumer_identity_verified': False}
        self.owner = patch('coding_worker_v2.agent.owner_cli.load_owner_runtime',
                           return_value=({'owner_node': 'fixture-node'}, object())).start()
        self.addCleanup(patch.stopall)
        patch.object(c, 'RESOLVER_BLOB', BLOB).start()
        self.run = patch.object(c.subprocess, 'run', side_effect=self.process).start()

    def process(self, *args, **kwargs):
        return subprocess.CompletedProcess(args[0], 0, json.dumps(self.receipt).encode(), b'')

    def lookup(self):
        return c.read_context('existing-owner-config', self.args, consumer='KMCP-V5')

    def test_valid_receipt_not_runtime_pass(self):
        result = self.lookup()
        self.assertTrue(result['local_owner_identity_checked'])
        self.assertFalse(result['consumer_identity_verified'])
        self.assertFalse(result['execution_authority'])
        self.assertEqual(result['runtime_status'], 'NOT_VERIFIED')
        self.assertEqual(result['independent_qc'], 'NOT_VERIFIED')
        self.owner.assert_called_once_with('existing-owner-config')
        self.assertEqual(self.run.call_args.args[0][3], RAW.decode())

    def test_owner_denied_no_exec(self):
        self.owner.side_effect = ToolError('SSH_NATIVE_OWNER_IDENTITY_REQUIRED')
        with self.assertRaises(ToolError):
            self.lookup()
        self.run.assert_not_called()

    def test_unreviewed_resolver_denied(self):
        self.resolver.write_text('# different bytes')
        with self.assertRaises(ToolError):
            self.lookup()
        self.run.assert_not_called()

    def test_mismatched_revision_denied(self):
        self.receipt['index_commit_sha'] = SOURCE
        with self.assertRaises(ToolError):
            self.lookup()

    def test_self_claimed_identity_denied(self):
        self.receipt['consumer_identity_verified'] = True
        with self.assertRaises(ToolError):
            self.lookup()

    def test_invalid_revision_denied_before_owner_load(self):
        self.args.expected_index_sha = 'main'
        with self.assertRaises(ToolError):
            self.lookup()
        self.owner.assert_not_called()
        self.run.assert_not_called()

    def test_cli_labels_fixed_by_entrypoint(self):
        suffix = ['--resolver', str(self.resolver), '--expected-index-sha', REV,
                  '--project', 'KMCP-V5']
        with patch.object(c, 'read_context', return_value={'status': 'fixture'}) as read:
            with patch('builtins.print'):
                self.assertEqual(ssh_cli.main(['source-context', '--config', 'existing', *suffix]), 0)
                self.assertEqual(read.call_args.kwargs['consumer'], 'KMCW-V3')
                self.assertEqual(circuit_cli.main(['--config', 'existing', 'source-context', *suffix]), 0)
                self.assertEqual(read.call_args.kwargs['consumer'], 'KMCP-V5')


if __name__ == '__main__':
    unittest.main()
