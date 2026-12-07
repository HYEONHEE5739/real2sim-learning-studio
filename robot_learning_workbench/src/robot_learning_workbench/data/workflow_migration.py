"""Allow existing producers to continue across the P2-01 package split.

Keys are the recorded workflow_code paths. Only exact source identities from
the pre-split release (d91712f) and this migration qualify. A later edit must
pass the ordinary comparison. Engine, task, model and calibration identities
remain independently checked.
"""

_PACKAGE_SPLIT = {
    'robot_learning_workbench/data/native.py': (
        'f46c3ee56645a3925bcede2dae712eea16d062876cc0c1f1f0887577085a3c64',
        '97edc0c368109dc3643d51d57366bb43636a632bda7b3f21a5bebd7be736d1a5',
    ),
    'robot_learning_workbench/engines/isaac/env_cfg.py': (
        '03d965cfda1cd9304d834eb40b602e61d50498607d1a27e475dbb9f86edda5f1',
        'ad22fba32990003d1ad966c958e13621cac659ab365e31145ccad59ad229588d',
    ),
    'robot_learning_workbench/engines/mujoco/annotation.py': (
        'a481f17aaaf1e73105fc6ffbf28f34f248640edadc350683803d861d80c0dad5',
        '3e08dc7e884af233fa8c84b7a33e7ea1dcddfd11eac849d9c218f60761c14e35',
    ),
    'robot_learning_workbench/engines/mujoco/control.py': (
        'cbb00cca6b98539a392214b19c36150bd8f0553f155ed2ea887f36326a0f65d7',
        '53e95a2413de867531c461bbc8b83df14bc9ff42798ac96012c5ebd1022e2aab',
    ),
    'robot_learning_workbench/engines/mujoco/model.py': (
        '759bb92ce8367ac6b64e201ed8155b5f708fe8cf290312fb1cabf572aa64d955',
        '6ee7602faa23dfbe13e9c19cfab97ec2cd8bb676ca51efe764a93b68b38f0c98',
    ),
    'robot_learning_workbench/engines/mujoco/state.py': (
        'b8611d5923b58c9f50e87d1729308d026ab2f0f7c783f658e46430eb1a83c474',
        '354d59fc61ed695abc453e2ce23363e419b28a20fb3c9a4c6d4505008e1df0e8',
    ),
    'robot_learning_workbench/recipe.py': (
        '1c893ef59c4d36b588e22354cb8946bf8cc5f8410aa920ddc16cf332d045cbff',
        'e8b44362b2b2aae5eee9e2d937347cd88ba876d7ed3d3a814ba26beac0286c09',
    ),
    'robot_learning_workbench/robot/calibration.py': (
        '51cfa88e0d9fa1afb2924b56b61a878baae90b7d46271905d6dea34231bd30bd',
        'a18dca0bae11ede04c7b2a6de01b01780d6d9f26f0d5b88a73bb9fed088d7e86',
    ),
    'robot_learning_workbench/robot/configuration.py': (
        'c25b2d584e677f694aafd5481181af88f99686809c7b4cb1f32aa627e3e90816',
        '2463a9262521ed90cf007d137988995f9c59fc64531d74e1f219b8894ea329b3',
    ),
    'robot_learning_workbench/robot/control.py': (
        '59e3ab4c027006205ef28c7f7f062bb890bb3e8ceb7f820dc2c9601efb1dc589',
        '8323190cdbaf16878c5de437fc067f28c6b2bdf72744b9720a231cd91874b0ed',
    ),
    'robot_learning_workbench/robot/effective_profile.py': (
        '4c7669a86806818846ab643270049522e17db41b16258bb66459f3f38e87b990',
        'd5a8831f65b827e725804dcf0c4980ba7d9c2ae5060b9ce065857195875a184b',
    ),
    'robot_learning_workbench/robot/registration.py': (
        'f8286dc233dee9b6170b530ae8e7282aa5ae5716c70c67aac473267348377636',
        '402f0a2c4f591941df26bdbdeb3d406db93bba182fe5e37772c6ffbcbe93047c',
    ),
    'scene_contract/atomic.py': (
        None,
        'fda2cd228f751b402929424ff4a9da99c2e8063f5ae63ea3ca244feecc5e2738',
    ),
    'scene_contract/effective_calibration.py': (
        None,
        '39cf117c8861e125b7670a6b7a2e5d247395d8fcd56d9163a8cffd3ed2e8dd76',
    ),
    'scene_contract/joint_targets.py': (
        None,
        '8f138de9d511c64b266a0f7200970825a9b9fb2ade00b2cad11de074e76ada13',
    ),
    'scene_contract/so101.py': (
        None,
        '3b014406e7994b7438a157386f80d464b710905504937bdfce65865cea4c6fda',
    ),
    'real2sim_builder/device_calibration.py': (
        None,
        'e3d157acd7f21d14ce8eaf70c154fbc238b3bfd239205aedeb82bc5f241877d0',
    ),
    'real2sim_builder/exporters/mjcf_articulation.py': (
        None,
        '14528267a0f733375de08e0a7ce0bf83eb08cb0f5d9d1fb90d85a7ded81e5f70',
    ),
    'real2sim_builder/native_isaac.py': (
        None,
        '90b635899f446610198f2bbe195ae82f1b9a6bfdc6bd54e06c0e5801a352f8e5',
    ),
    'real2sim_builder/native_mujoco/control.py': (
        None,
        '8ee06b4ce14bd5e4018ce57906756dc5134f27d5c2bc27e6338c31478cd87357',
    ),
    'real2sim_builder/native_mujoco/model.py': (
        None,
        '3d633e9bd69e4c3805ab180715ecb0f4849e76abb39c188d0b518098987340a0',
    ),
    'real2sim_builder/native_mujoco/state.py': (
        None,
        'b8611d5923b58c9f50e87d1729308d026ab2f0f7c783f658e46430eb1a83c474',
    ),
    'real2sim_builder/project.py': (
        None,
        '70ee1abe2ea221f4c134bd9202f2fd79544205c70f1c7c7fb086f3863a57eda6',
    ),
}


def same_workflow_after_package_split(before, after):
    """Recognize only the known forward transition between code fingerprints."""
    from collections.abc import Mapping

    if not isinstance(before, Mapping) or not isinstance(after, Mapping):
        return False
    return all(
        before.get(path) == after.get(path)
        or _PACKAGE_SPLIT.get(path) == (before.get(path), after.get(path))
        for path in before.keys() | after.keys()
    )
