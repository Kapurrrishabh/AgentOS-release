"""Python reads this file at the start of every AgentOS that a test starts as a program of its own.

The stand-ins for coding agents write down what they were asked, beside their own file. A real
agent may not do that in its sandbox. The product has no switch for it, so the tests change the
rules here.
"""

import importlib.abc
import importlib.util
import sys

NAME = "app.security.agent_sandbox"
WORDS = "app.here"
_seen: set[str] = set()


class _Afterwards(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):  # type: ignore[no-untyped-def]
        if name not in {NAME, WORDS} or name in _seen:
            return None
        _seen.add(name)
        spec = importlib.util.find_spec(name)
        assert spec is not None and spec.loader is not None
        run = spec.loader.exec_module

        def and_then(module):  # type: ignore[no-untyped-def]
            run(module)
            if name == WORDS:
                module._words = ()  # The tests know the sentences as they are said on a Mac.
                return
            from app.tests.fake_agent import may_write_beside_itself

            module._own_places = may_write_beside_itself(module._own_places)
            module._this_python = list  # The stand-ins are written for this very Python.

        spec.loader.exec_module = and_then  # type: ignore[method-assign]
        return spec


sys.meta_path.insert(0, _Afterwards())
