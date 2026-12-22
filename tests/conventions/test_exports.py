import importlib
import inspect
import pkgutil

import tasksmith

FRONTEND_MODULES = ("tasksmith.cli", "tasksmith.mcp", "tasksmith.frontend")


def _modules():
    mods = [tasksmith]
    for info in pkgutil.walk_packages(tasksmith.__path__, prefix="tasksmith."):
        mods.append(importlib.import_module(info.name))
    return mods


def _cross_module_bindings(module):
    for binding, obj in vars(module).items():
        if not (inspect.isfunction(obj) or inspect.isclass(obj)):
            continue
        owner = getattr(obj, "__module__", None) or ""
        if owner == module.__name__ or not (owner == "tasksmith" or owner.startswith("tasksmith.")):
            continue
        yield binding, obj, importlib.import_module(owner)


def test_cross_module_imports_are_listed_in_source_all():
    missing = [
        f"{mod.__name__}.{binding} -> {owner.__name__}.{obj.__name__}"
        for mod in _modules()
        for binding, obj, owner in _cross_module_bindings(mod)
        if not obj.__name__.startswith("_") and obj.__name__ not in getattr(owner, "__all__", ())
    ]
    assert not missing, "imported names missing from the source module's __all__:\n" + "\n".join(missing)


def test_frontend_modules_import_no_private_names():
    private = [
        f"{mod.__name__}.{binding} -> {owner.__name__}.{obj.__name__}"
        for mod in _modules()
        if mod.__name__ in FRONTEND_MODULES
        for binding, obj, owner in _cross_module_bindings(mod)
        if obj.__name__.startswith("_")
    ]
    assert not private, "private names imported across modules:\n" + "\n".join(private)


def test_every_all_entry_resolves():
    unresolved = [
        f"{mod.__name__}.{name}"
        for mod in _modules()
        for name in getattr(mod, "__all__", ())
        if not hasattr(mod, name)
    ]
    assert not unresolved, "__all__ entries that do not resolve:\n" + "\n".join(unresolved)
