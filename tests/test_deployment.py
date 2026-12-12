import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import test_registrations as base

ROOT = Path(__file__).resolve().parents[1]


class DeploymentTests(unittest.TestCase):
    request = base.HttpTests.request

    def test_vercel_bootstrap_imports_platform_runtime_without_name_collision(self):
        # Vercel imports its own package before loading our handler. Keep the
        # project first on sys.path, as in production, to catch module shadowing.
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory) / 'vercel_runtime'
            runtime.mkdir()
            (runtime / '__init__.py').touch()
            (runtime / 'vc_init.py').write_text('from api.index import handler as vc_handler\n')
            result = subprocess.run(
                [sys.executable, '-c',
                 'import sys; sys.path.append(sys.argv[1]); '
                 'from vercel_runtime.vc_init import vc_handler; '
                 'from http.server import BaseHTTPRequestHandler; '
                 'assert issubclass(vc_handler, BaseHTTPRequestHandler)', directory],
                cwd=ROOT, capture_output=True, text=True,
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_build_removes_old_static_files_and_private_roots_are_excluded(self):
        output = ROOT / 'dist'
        output.mkdir(exist_ok=True)
        (output / 'old-private-marker.txt').write_text('test only')
        subprocess.run([sys.executable, str(ROOT / 'scripts/build_vercel.py')], check=True, capture_output=True)
        self.assertEqual([file.name for file in output.iterdir()], ['.gitkeep'])
        config = json.loads((ROOT / 'vercel.json').read_text())
        self.assertEqual(config['outputDirectory'], 'dist')
        self.assertEqual(config['rewrites'], [{'source': '/(.*)', 'destination': '/api/index'}])
        exclusions = config['functions']['api/index.py']['excludeFiles']
        self.assertIn('data/**', exclusions)
        self.assertIn('exports/**', exclusions)
        ignored = (ROOT / '.vercelignore').read_text().splitlines()
        for private in ['data', 'exports', '.env', '.env.*', '.git']:
            self.assertIn(private, ignored)

    def test_missing_cloud_configuration_never_falls_back_to_local_files(self):
        import api.index
        import cloud_runtime
        self.handler = api.index.handler
        with patch.object(cloud_runtime, '_services', None), patch.dict(os.environ, {}, clear=True):
            for path in ['/', '/api/event', '/api/admin/registrations']:
                status, response, _ = self.request(path)
                self.assertEqual(status, 503)
                self.assertNotIn(b'DATABASE_URL', response)
            self.assertEqual(self.request('/data/admin-access.txt')[0], 404)
            self.assertEqual(self.request('/admin')[0], 200)
