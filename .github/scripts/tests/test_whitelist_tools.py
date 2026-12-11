# -*- coding: utf-8 -*-
"""Tests of whitelist_tools.py, which lists the tool names for the server.

No test reaches a database. The fixtures copy the real lib/telemetry.py into a
temporary tree, so the name rules under test are the client's own.
"""
from __future__ import unicode_literals

import io
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, os.pardir, os.pardir, os.pardir))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, os.path.join(REPO, 'lib'))

import telemetry  # noqa: E402
import whitelist_tools as wt  # noqa: E402


class Names(unittest.TestCase):

    def setUp(self):
        self.root = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.root, 'lib'))
        shutil.copy(os.path.join(REPO, 'lib', 'telemetry.py'),
                    os.path.join(self.root, 'lib', 'telemetry.py'))

    def tearDown(self):
        shutil.rmtree(self.root)

    def button(self, rel):
        path = os.path.join(self.root, *rel.split('/'))
        os.makedirs(path)
        with io.open(os.path.join(path, 'script.py'), 'w', encoding='utf-8') as fh:
            fh.write('pass\n')

    def test_the_name_is_the_folder_without_the_suffix(self):
        self.button('A.tab/B.panel/Select Same Family.pushbutton')
        self.button('A.tab/B.panel/Grid Sync.pushbutton')
        names, rejected = wt.collect(self.root)
        self.assertEqual(names, ['Grid Sync', 'Select Same Family'])
        self.assertEqual(rejected, [])

    def test_the_suffix_is_read_without_regard_to_case(self):
        self.button('A.tab/Next Sheet.PushButton')
        self.assertEqual(wt.collect(self.root)[0], ['Next Sheet'])

    def test_other_bundles_and_the_git_folder_are_not_tools(self):
        self.button('A.tab/Tool.pushbutton')
        os.makedirs(os.path.join(self.root, 'A.tab', 'B.panel'))
        os.makedirs(os.path.join(self.root, '.git', 'x.pushbutton'))
        self.assertEqual(wt.collect(self.root)[0], ['Tool'])

    def test_a_name_used_twice_is_listed_once(self):
        self.button('A.tab/One.panel/Same.pushbutton')
        self.button('A.tab/Two.panel/Same.pushbutton')
        self.assertEqual(wt.collect(self.root)[0], ['Same'])

    def test_names_the_server_rejects_are_reported_not_listed(self):
        self.button('A.tab/Fine.pushbutton')
        bad_names = ["Bad'Name", 'Bad`Name', 'x' * 101]
        if os.name != 'nt':  # Windows cannot hold a folder with these
            bad_names += ['Bad<Name', 'Bad"Name', 'Bad>Name']
        for bad in bad_names:
            self.button('A.tab/{0}.pushbutton'.format(bad))
        names, rejected = wt.collect(self.root)
        self.assertEqual(names, ['Fine'])
        self.assertEqual(len(rejected), len(bad_names))

    def test_main_fails_on_a_rejected_name_and_writes_the_json(self):
        self.button('A.tab/Fine.pushbutton')
        out = os.path.join(self.root, 'names.json')
        self.assertEqual(wt.main(['--root', self.root, '--out', out]), 0)
        with io.open(out, encoding='utf-8') as fh:
            self.assertEqual(json.load(fh), ['Fine'])
        self.button("A.tab/No'Good.pushbutton")
        self.assertEqual(wt.main(['--root', self.root]), 1)

    @unittest.skipIf(sys.version_info[0] < 3,
                     'the workflow runs on Python 3; a Python 2 file system may be ASCII')
    def test_a_non_ascii_name_survives_the_json(self):
        self.button('A.tab/Caf\u00e9 Tool.pushbutton')
        out = os.path.join(self.root, 'names.json')
        wt.main(['--root', self.root, '--out', out])
        with io.open(out, encoding='utf-8') as fh:
            text = fh.read()
        self.assertEqual(text, text.encode('ascii').decode('ascii'))
        self.assertEqual(json.loads(text), ['Caf\u00e9 Tool'])


class RealTree(unittest.TestCase):

    def test_every_pushbutton_of_the_repository_is_accepted_and_counted(self):
        names, rejected = wt.collect(REPO)
        self.assertEqual(rejected, [])
        self.assertEqual(names, sorted(set(names)))
        self.assertTrue(names)
        # The same set the client reports for each pushbutton folder.
        expected = set()
        for rel in wt.pushbutton_folders(REPO):
            expected.add(telemetry.tool_name(rel))
        self.assertEqual(set(names), expected)


if __name__ == '__main__':
    unittest.main()
