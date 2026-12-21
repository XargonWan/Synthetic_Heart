from plugins.vox_plugin import VoxPlugin
from core.vox_registry import VOX_REGISTRY


def test_builtin_vox_engines_registered() -> None:
    """Ensure the expected Vox engines are available after plugin initialization."""
    saved_modules = VOX_REGISTRY._engine_modules.copy()
    saved_meta = VOX_REGISTRY._engine_meta.copy()
    saved_instances = VOX_REGISTRY._instances.copy()
    try:
        for name in list(VOX_REGISTRY.get_available_engines()):
            VOX_REGISTRY.unregister_engine(name)
        VoxPlugin()
        engines = set(VOX_REGISTRY.get_available_engines())
        # No engine is built in: local voices (KittenTTS) and cloud ones come from
        # extensions and external endpoints.
        assert engines == set()
    finally:
        VOX_REGISTRY._engine_modules.clear()
        VOX_REGISTRY._engine_modules.update(saved_modules)
        VOX_REGISTRY._engine_meta.clear()
        VOX_REGISTRY._engine_meta.update(saved_meta)
        VOX_REGISTRY._instances.clear()
        VOX_REGISTRY._instances.update(saved_instances)
