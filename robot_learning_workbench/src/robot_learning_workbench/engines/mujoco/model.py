"""Compatibility imports for native MuJoCo model."""
from real2sim_builder.native_mujoco.model import (
    JOINTS as JOINTS,
    ModelBindings as ModelBindings,
    ModelConfig as ModelConfig,
    _load_modular_model as _load_modular_model,
    apply_visual_gamma as apply_visual_gamma,
    build_model as build_model,
    build_native_model as build_native_model,
    execution_urdf as execution_urdf,
    package_asset as package_asset,
    robot_xml as robot_xml,
    transform as transform,
)
