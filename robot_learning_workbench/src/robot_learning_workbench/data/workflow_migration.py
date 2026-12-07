"""Recognize exact code identities across audited workflow implementation moves.

Keys are recorded workflow_code paths. Engine, task, model and calibration
identities remain independently checked.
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

# From the P2-01 revision (b37869a) to the shared engine workflow.
_ENGINE_COMMON = {
    'robot_learning_workbench/engines/common.py': (
        None,
        'ec53d6e0dbf7a394ba9fbe79be04cc354cc059f3a86eb14828b3e92b856bacbd',
    ),
    'robot_learning_workbench/engines/isaac/annotation.py': (
        'b4119c23be56200cc5b3020c67e76eb33b0a26fb4bb9b5df381d84610f4c92af',
        '6cc8cc2dc6ff0ec3b6dd96aa86aa860eba4d7b7646b4425daccf0f8ad006fabc',
    ),
    'robot_learning_workbench/engines/isaac/datagen.py': (
        '2ede9d1b1edf4420a8e8361efabf3ffb506a77d086d08dbe7a5f26f5d8fde89a',
        '1fd47aba489e4cea039fd45b1370180722d7ae7695b9a35fa633d995bbd9bddf',
    ),
    'robot_learning_workbench/engines/isaac/evaluation.py': (
        'd7479620cbd3abeda5862cfc54fe308f0918cd76f97cf31d547fdff4d4ef218d',
        'b79096179fa9a97a4558a0e608e9f87621b813456cb4a15e7eb9b2f4f5a5b202',
    ),
    'robot_learning_workbench/engines/isaac/source.py': (
        '114c26fb6a455f01d605aaebc5f0352ffa91ae7b6b9384004f14f13d733f1cb3',
        'fdc35a662b5fa7250560541eb052cce13d82b1765cca5edb6311288ef478f207',
    ),
    'robot_learning_workbench/engines/mujoco/annotation.py': (
        '3e08dc7e884af233fa8c84b7a33e7ea1dcddfd11eac849d9c218f60761c14e35',
        'a5d7436ad72cb6050c5f4f5365e99ea463161492252c975e8b9023310a7deab3',
    ),
    'robot_learning_workbench/engines/mujoco/datagen.py': (
        '2d92cfe0615a53c3b0028d099aa3a36745242ae498cc7a88901f5dd7bbf4588e',
        'c12538863a426bbdf7b856545fe915d5e609f249da3bc1aea787a1b84a7ee37e',
    ),
    'robot_learning_workbench/engines/mujoco/evaluation.py': (
        '113d563733c5c9ab4fb10c866b68bb26d096d57f53d56848adbc121c71bd22d0',
        '831c79218cbe097178565b2019d89a222192f8950240fef770eb732712ed7d2e',
    ),
    'robot_learning_workbench/engines/mujoco/source.py': (
        '691b0f151c570dc0d82597c891753fd808fefbc7dd714505278be8f3cd5b5e93',
        'a072399e7f594ba12781cf2f7b11b50a80b90a9ed905dc4dc848344c9c482e5a',
    ),
    'robot_learning_workbench/recipe.py': (
        'e8b44362b2b2aae5eee9e2d937347cd88ba876d7ed3d3a814ba26beac0286c09',
        'd2e920076f97d29ad35b87678b4e76bd5145718f9975279135c813760323e811',
    ),
}

# From P2-02 (4ab43ff) to the extracted orchestration modules.
_MODULE_EXTRACTION = {
    'robot_learning_workbench/data/native.py': (
        '97edc0c368109dc3643d51d57366bb43636a632bda7b3f21a5bebd7be736d1a5',
        '3b089c3ab9d872f7d1d6ce6442684f786c15bc2014214497932dc6e281a93626',
    ),
    'robot_learning_workbench/ipc.py': (
        None,
        '9bc45c9bc6bc04dd400a233df5e82cae811c95270f65e05575fa54e6e5de1a3d',
    ),
    'robot_learning_workbench/preview.py': (
        None,
        '217549d9c3435052cd3e918610f3ef8e7e26ee7e032c0d41fcd45b110dd8dd04',
    ),
    'robot_learning_workbench/recipe.py': (
        'd2e920076f97d29ad35b87678b4e76bd5145718f9975279135c813760323e811',
        '4d396d4d1eadf990361ad7e8944c9851b6f2a8c785d549c8f96ff96bbdbbcdb8',
    ),
    'robot_learning_workbench/recipe_inputs.py': (
        None,
        '2b767d53079049f0deb5f3abdd0dcb9fe03cc29aefe1d3f83203a3c1b6444bd1',
    ),
    'robot_learning_workbench/run.py': (
        'e532cda7a50096e12ba517e4acdd2991b89dc9ab41d1ec96b6649cfdb316b3bb',
        '533f71de11d4c03029542656c929b9575b65307200769bad2a56e04c743a87f1',
    ),
    'robot_learning_workbench/tasks/geometry2d.py': (
        None,
        '872a2d9308e88d408cb4abf960cbaa6790d4b8b8d28c24edd86e23cbec5a8785',
    ),
    'robot_learning_workbench/tasks/placement.py': (
        '573f42ec1a440f325ddce608a1c6aee112e6e4743b7429a4808bec9c5732a437',
        '727d569e5d24ec1fb7a9633710adff93c50d8e476ce7248c5475ff570637d6cd',
    ),
    'real2sim_builder/blender_worker.py': (
        None,
        '054571c4988b6e75e5ab96576dcb4ca88234de04e1a86ea382a55cae67ecbfdf',
    ),
    'real2sim_builder/mujoco_renderer.py': (
        None,
        '68851fd77fe8e13dd27dc920248fa2a295084c1a8e51a67ee94720a1b42224df',
    ),
    'real2sim_builder/rendering.py': (
        'c70e33ed12a8797a0040763c4b2337dbdd7eb8d2b76461a688fb0948807f9438',
        '6064d178e3aafabf83f01dc1a495484220087764ed8d0461bb2b3016b6d319a4',
    ),
}


# P2-04 removes duplication while retaining the recorded bytes and protocol.
_UTILITY_SHARED = {
    'real2sim_builder/capture.py': (
        '21d95f10041e6a3b7f17577890ce254c627aab2a5c5c777a7e5a96b37b3d42b9',
        '7a4a2568d6bba92916727ae67ff9705cad3c804f725115bb8c01e3c85d903c78',
    ),
    'real2sim_builder/files.py': (
        '2158108384c523dbb466c2f21675d28f7ad6ab23e1bd0aae4707975ffd2606fc',
        'd2ca6987edf7bd982a2cc112f775a5ca3cfc9f9ac94b7fe69df31c3f46508cc8',
    ),
    'real2sim_builder/project.py': (
        '70ee1abe2ea221f4c134bd9202f2fd79544205c70f1c7c7fb086f3863a57eda6',
        'acf84b8865f64b5f67bcaaf3f0b24c695eb43d2813e14e801baea6efbb64b699',
    ),
    'real2sim_builder/scene.py': (
        'ca789744331e512e0bc8595dd5a85290a474646d0f8a8f675a956be62cb6493f',
        '75c43b111f7d2f97cfe824a74f330f5f0a2e898172ea98b5fd52916ce93d3a2b',
    ),
    'real2sim_builder/exporters/mjcf.py': (
        '804b3f28c6407437481819e664089a1caef284c02b397defa3c52c3630482108',
        'f09702c108a4d2e15c7787fb1041e9d57878880b5500d33cdf540145a100c967',
    ),
    'real2sim_builder/exporters/mjcf_articulation.py': (
        '14528267a0f733375de08e0a7ce0bf83eb08cb0f5d9d1fb90d85a7ded81e5f70',
        '1dc9f72ec2d8db9343f4ce1e2a30645d6c80a0ef32b90bc0d3ffe5473fecc67e',
    ),
    'robot_learning_workbench/recipe.py': (
        '4d396d4d1eadf990361ad7e8944c9851b6f2a8c785d549c8f96ff96bbdbbcdb8',
        'b742a0a93a2ac38116b57fec2f881b4d36b1853ba5da64fc6179eacaa9ee8249',
    ),
    'robot_learning_workbench/robot/devices.py': (
        '57b34b6ed19780ba01c5d89759e2c1eec5fc831a9a6c76017357c36ab89d2a74',
        'c48e3ed6fa60f90cf8c89bbd23887226153e8fada81b2def4a86a79d1c88e17d',
    ),
    'robot_learning_workbench/robot/live.py': (
        'f5bb50e93f6a07dc25f83d1bf07cb430a2ed1c0e85d516ac0f795cbe22f928f6',
        '697e4569654db6f83adb9a80bbcd9c1afde04ce1041fe4d4aab917f3a60e80b1',
    ),
    'robot_learning_workbench/robot/real_sim.py': (
        'e92509bd9c3ad66d3e4e41cdd44dc0333d358a4e919483a01e782ddf28b4450a',
        'c7627267bc213b7a66b6db26403f726ce44456c9ed5aa8de977f0618300fa47d',
    ),
    'robot_learning_workbench/robot/scene_observation.py': (
        '90a48426da9fcc16126cd650483a34e6ce86d8e8bf6ec4e4b2eaa50aa5bd9ce1',
        '5e9b56065d278d0019ae017b7956f952fca5e753e43610ed380f5b6aa20e42b4',
    ),
    'robot_learning_workbench/robot/session.py': (
        '1e584e38dcb2d1fc66c21f39ef922a381973ed5ab5a503e1edb3b8a1da037bc3',
        '5b7cb1a65f43dd9958efbf62da277885c078296d472a3ed443d582e0371be045',
    ),
    'robot_learning_workbench/robot/session_devices.py': (
        'eca3b2623dd513b8950c6f01af99543825212a905ac9b9a58d458d5be04c614a',
        '349a5129dbde9d99a0aeb2745db76d5f3194bb313c623161ed337f1b39c1551a',
    ),
    'robot_learning_workbench/robot/session_loop.py': (
        None,
        '505895c9e1e364b6d420d7e34b8e446b81a08bc33bf92672c91e07ba3cb6bfad',
    ),
}


def same_workflow_after_package_split(before, after):
    """Recognize only forward transitions between recorded migration fingerprints."""
    from collections.abc import Mapping

    if not isinstance(before, Mapping) or not isinstance(after, Mapping):
        return False
    for path in before.keys() | after.keys():
        old, new = before.get(path), after.get(path)
        if old == new:
            continue
        for table in (_PACKAGE_SPLIT, _ENGINE_COMMON, _MODULE_EXTRACTION, _UTILITY_SHARED):
            transition = table.get(path)
            if transition and old == transition[0]:
                old = transition[1]
                if old == new:
                    break
        else:
            return False
    return True


def same_placement_after_module_move(before, after, workflow):
    """Recognize the exact placement source move only with the pinned 2D helper."""
    from collections.abc import Mapping
    from pathlib import Path

    if not isinstance(before, Mapping) or not isinstance(after, Mapping) or before.keys() != after.keys():
        return False
    placement = 'robot_learning_workbench/tasks/placement.py'
    geometry = 'robot_learning_workbench/tasks/geometry2d.py'
    if (workflow.get(placement) != _MODULE_EXTRACTION[placement][1]
            or workflow.get(geometry) != _MODULE_EXTRACTION[geometry][1]):
        return False
    changed = [path for path in before if before[path] != after[path]]
    return (len(changed) == 1 and Path(changed[0]).as_posix().endswith('/' + placement)
            and (before[changed[0]], after[changed[0]]) == _MODULE_EXTRACTION[placement])
