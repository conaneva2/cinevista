import sys
import unittest
from pathlib import Path
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))
from check_emulator_upstreams import check_source


class UpstreamTracking(unittest.TestCase):
    def test_recovered_commit_does_not_confirm_live_head(self):
        source = {'repo': 'old/fork', 'reviewed': 'abcd', 'fallback_repo': 'base/repo'}
        def fetch(url):
            if '/old/' in url:
                raise HTTPError(url, 404, 'Not Found', {}, None)
            self.assertTrue(url.endswith('/base/repo/git/commits/abcd'))
            return {'sha': 'abcd'}
        visible, message = check_source(source, fetch)
        self.assertFalse(visible)
        self.assertIn('base/repo/tree/abcd', message)

    def test_rate_limit_does_not_trigger_fallback(self):
        def fetch(url):
            raise HTTPError(url, 403, 'Forbidden', {}, None)
        with self.assertRaises(HTTPError):
            check_source({'repo': 'old/fork', 'reviewed': 'abcd', 'fallback_repo': 'base/repo'}, fetch)
