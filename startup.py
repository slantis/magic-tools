# -*- coding: utf-8 -*-
"""Boot of Magic Tools: on the first Idling, arm the launcher and hide the
Favorites tools that are not starred (lib/lab_startup.py does the work).

Boot changes no pyRevit settings. It sends usage data only for a user who
opted in to it (lib/telemetry.py, TELEMETRY.md), and then on a background
thread; it never asks, since the question waits for the first click of a tool.
"""
import os


# pyRevit runs the startup scripts of every extension in ONE IronPython engine,
# so they share one sys.modules. Another extension that also ships modules
# called lab_startup, favbar, favorites... and loads first leaves them cached,
# and a plain `import lab_startup` here would get ITS module back: this
# extension's boot would never run and its Favorites panel would show every
# tool. So before importing, the entries of sys.modules that carry the name of
# one of this extension's lib modules but come from somewhere else are dropped,
# and this lib goes first on sys.path. Not restored afterwards: the other
# extension's modules stay alive through the references its own handlers hold.
def _isolate_own_lib():
    """Make `import lab_startup` load THIS extension's lib/lab_startup.py.

    Returns False (and touches nothing) when this extension has none. Never
    raises: a failed purge leaves the plain import.
    """
    try:
        import sys
        lib = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lib')
        if not os.path.isfile(os.path.join(lib, 'lab_startup.py')):
            return False
        own = set(['lab_startup'])
        for entry in os.listdir(lib):
            if entry.endswith('.py'):
                own.add(entry[:-3])
            elif os.path.isfile(os.path.join(lib, entry, '__init__.py')):
                own.add(entry)
        under = os.path.normcase(os.path.abspath(lib)) + os.sep
        for name in list(sys.modules.keys()):
            if name.split('.')[0] not in own:
                continue
            module = sys.modules.get(name)
            where = getattr(module, '__file__', None) if module is not None else None
            if where:
                if os.path.normcase(os.path.abspath(where)).startswith(under):
                    continue            # already this extension's own
            elif module is not None and name in sys.builtin_module_names:
                continue                # a builtin that shares the name: leave it
            del sys.modules[name]       # another extension's, or a stale None
        while lib in sys.path:
            sys.path.remove(lib)
        sys.path.insert(0, lib)
    except Exception:
        pass
    return True


try:
    if _isolate_own_lib():
        import lab_startup  # noqa: F401
except ImportError:
    # An ImportError raised INSIDE a lab_startup that does exist is a broken
    # boot, not an absence: say so.
    if os.path.isfile(os.path.join(os.path.dirname(__file__), 'lib', 'lab_startup.py')):
        import traceback
        traceback.print_exc()
except Exception:
    import traceback
    traceback.print_exc()
