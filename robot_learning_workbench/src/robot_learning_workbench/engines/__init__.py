"""Concrete simulation modules; importing this package starts no engine."""


def datagen_config_resolver(engine):
    """Compatibility dispatch for callers without an injected engine resolver."""
    if engine == 'mujoco':
        from .mujoco.source import resolved_model_config

        return resolved_model_config
    if engine == 'isaac':
        from .isaac.source import settings_for

        return settings_for
    raise ValueError('Unsupported DataGen engine')
