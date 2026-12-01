"""Local, owner-scoped Central Registry source preflight, not an MCP tool or grant."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

from .tools import ToolError

# Reviewed resolver blob from PR530, Engineering Knowledge Gate run 46520643716.
RESOLVER_BLOB = 'ecb871bdf951d06d66e898d2e42784a206cd0423'
SHA = re.compile(r'[0-9a-f]{40}')
CONSUMERS = frozenset({'KMCW-V3', 'KMCP-V5'})


def add_arguments(parser):
    parser.add_argument('--resolver', required=True, help='Reviewed local resolver file')
    parser.add_argument('--expected-index-sha', required=True)
    parser.add_argument('--project', required=True)


def read_context(config, args, *, consumer):
    if consumer not in CONSUMERS:
        raise ToolError('REGISTRY_CONSUMER_INVALID')
    revision = args.expected_index_sha
    if not isinstance(revision, str) or not SHA.fullmatch(revision):
        raise ToolError('REGISTRY_INDEX_SHA_INVALID')
    # Authenticate against the existing owner-only config, UID and queue.
    # No new runtime, dispatch, model call, or remote principal is created.
    from .owner_cli import load_owner_runtime
    ctx, _ = load_owner_runtime(config)
    file = Path(args.resolver)
    if not file.is_file() or file.stat().st_size > 131072:
        raise ToolError('REGISTRY_RESOLVER_UNAVAILABLE')
    raw = file.read_bytes()
    digest = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
    if digest != RESOLVER_BLOB:
        raise ToolError('REGISTRY_RESOLVER_BLOB_MISMATCH')
    # Execute only the exact reviewed bytes already hashed, not a mutable path.
    try:
        p = subprocess.run(
            [sys.executable, '-I', '-c', raw.decode('utf-8'), '--consumer', consumer,
             '--project', args.project, '--expected-index-sha', revision],
            capture_output=True, timeout=100, check=False)
        if len(p.stdout) > 65536:
            raise ToolError('REGISTRY_RECEIPT_TOO_LARGE')
        receipt = json.loads(p.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        raise ToolError('REGISTRY_LOOKUP_UNAVAILABLE') from None
    if p.returncode or not isinstance(receipt, dict):
        raise ToolError('REGISTRY_LOOKUP_BLOCKED')
    if (receipt.get('schema') != 'KEBUNATE_GITHUB_SOURCE_LOOKUP_RECEIPT_V1'
            or receipt.get('status') != 'SOURCE_LOOKUP_OK'
            or receipt.get('consumer_id') != consumer
            or receipt.get('index_commit_sha') != revision
            or receipt.get('expected_index_sha') != revision
            or receipt.get('execution_authority') is not False
            or receipt.get('consumer_identity_verified') is not False
            or not SHA.fullmatch(str(receipt.get('resolved_source_sha', '')))):
        raise ToolError('REGISTRY_RECEIPT_INVALID')
    # This proves invocation from a locally owner-checked candidate entrypoint,
    # not the identity of a deployed service or an independent verifier.
    return {**receipt, 'consumer_entrypoint': 'OWNER_LOCAL_CLI',
            'local_owner_identity_checked': True,
            'owner_node': ctx['owner_node'],
            'resolver_blob_sha': digest,
            'runtime_status': 'NOT_VERIFIED',
            'consumer_identity_verified': False,
            'independent_qc': 'NOT_VERIFIED',
            'remote_authentication': False, 'execution_authority': False}
