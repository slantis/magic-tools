# -*- coding: utf-8 -*-
"""List the tool names the usage data server has to whitelist.

The telemetry workflow runs this over the tagged tree, then adds to the
server's "tools" table every name it does not hold yet. The name of a tool is
the folder name of its .pushbutton without the suffix, derived by tool_name()
of lib/telemetry.py itself (loaded from the tree under --root, so the client
and this script cannot disagree).

    python .github/scripts/whitelist_tools.py --root . [--out names.json]

Prints one name per line and, with --out, writes them as a sorted JSON array
(plain ASCII, non-ASCII names \\u-escaped). Exit code 1 when no .pushbutton folder is
found, or when one has a name the server would reject (empty, over 100 characters or with
one of < > " ' `): its runs could never be counted, so rename the folder.
Two folders with the same name are listed once.

Runs on Python 2.7 and 3.
"""
from __future__ import print_function

import argparse
import io
import json
import os
import sys

TELEMETRY = os.path.join('lib', 'telemetry.py')
PUSHBUTTON = '.pushbutton'


def load_telemetry(root):
    """The lib/telemetry.py module of the tree under root."""
    path = os.path.join(root, TELEMETRY)
    if sys.version_info[0] >= 3:
        import importlib.util
        spec = importlib.util.spec_from_file_location('mt_telemetry', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    import imp
    return imp.load_source('mt_telemetry', path)


def pushbutton_folders(root):
    """Repo-relative POSIX paths of every *.pushbutton folder under root,
    sorted. The .git folder is skipped; a pushbutton is never searched for
    nested ones."""
    found = []
    for dirpath, dirnames, _files in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != '.git']
        for name in list(dirnames):
            if name.lower().endswith(PUSHBUTTON):
                rel = os.path.relpath(os.path.join(dirpath, name), root)
                found.append(rel.replace(os.sep, '/'))
                dirnames.remove(name)
    return sorted(found)


def collect(root):
    """(names, rejected): the sorted, de-duplicated tool names under root, and
    the folders whose name tool_name() refuses."""
    if isinstance(root, bytes):  # a Python 2 command-line argument
        root = root.decode(sys.getfilesystemencoding() or 'utf-8')
    telemetry = load_telemetry(root)
    names, rejected = set(), []
    for rel in pushbutton_folders(root):
        name = telemetry.tool_name(rel)
        if name is None:
            rejected.append(rel)
        else:
            names.add(name)
    return sorted(names), rejected


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--root', required=True, help='the work tree to read')
    parser.add_argument('--out', help='write the names here as a JSON array')
    args = parser.parse_args(argv)

    names, rejected = collect(args.root)
    for rel in rejected:
        print(u'::error::{0}: the server would reject this tool name; rename the '
              u'folder (no < > " \' `, 1 to 100 characters)'.format(rel),
              file=sys.stderr)
    if not names:
        print(u'::error::no usable .pushbutton folder found under the root',
              file=sys.stderr)
        return 1
    if args.out:
        text = json.dumps(names, indent=1)
        if isinstance(text, bytes):
            text = text.decode('ascii')
        with io.open(args.out, 'w', encoding='utf-8', newline='\n') as fh:
            fh.write(text + u'\n')
    for name in names:
        out = u'{0}\n'.format(name)
        if sys.version_info[0] < 3:
            out = out.encode('utf-8')
        sys.stdout.write(out)
    return 1 if rejected else 0


if __name__ == '__main__':
    sys.exit(main())
