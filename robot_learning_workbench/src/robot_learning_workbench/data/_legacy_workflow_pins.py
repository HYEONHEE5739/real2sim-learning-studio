"""Audited Native producer identities from d91712f through ed7e9cb.

Each stage/engine maps a producer-orchestration digest to the compatible core digests.
Both are SHA-256 of canonical JSON of the respective historical workflow_sources entries.
The alternatives cover optional Builder bindings and Source device profiles.
The per-file tables below support comparisons between two unversioned records.
"""

LEGACY_V1_WORKFLOWS = {
    ('datagen', 'isaac'): {
        '855a96cbc93cf51b4c550f6f3caf89f0fd76b4451091099c309e0149ea7b0969': (  # d91712f
            '9061ee6e94dac502248d0deb8dda6cae369c1cdf81a8967509352414c8ef1857',
        ),
        '6d7352ea6482dc51eca3e0b860abd1547f5a56502c0ecf13ab9aa252a9b2d0a1': (  # b37869a
            'cdad8838900eacb4d0d93c35e4fc79cbbc13f8c47e65fa14c4f6b716e78bc7ff',
            '86aa812619c87b215386193ddc62b42c876d1193caf4885026bff57cbc50fb38',
        ),
        '3071c78c6137209ae7f34962f72f112199aa6dcd5b0deb0b43ad0e4df744d56a': (  # 2960e4c
            'cdad8838900eacb4d0d93c35e4fc79cbbc13f8c47e65fa14c4f6b716e78bc7ff',
            '86aa812619c87b215386193ddc62b42c876d1193caf4885026bff57cbc50fb38',
        ),
        '73cc0bb0941ed3264ae51d47b12efe3cbf4c574c0bb5e9b748e8ee8ce8af51e6': (  # 0c63516
            '68a8fd73f1e803d330d13c703a086b28915373a260244be0119ff1791183331d',
            '623d6629616d9bda622934c85a574db56afbd9d57b07ed77b9acf31b7a97b347',
        ),
        '3534b49559a39ec15e5ba1c3d133534c85a5df2be71866f2d8c3b23a5a814424': (  # 9f15eba
            'c07ce9d5d0dc13d4001cea3036b094567873edaa42348e13ac07ef0daed0d38d',
            '5ba943d345457035cf59bad758612f0d5b18150f8de43bdba3e7b4a744b3b838',
        ),
        '8950a6e3ace5acc32c6fc7eb915b22adabbfc7287d185385a758b29823d73dd2': (  # f3caf6c
            '8da0897c6cd1c683cc39ff777498d2dc482b6a22224015eccc544758bff66610',
            'ebcc264c98fae346ad0627f4a5628de14caa172d43ba4976332f3b12a17eec9e',
            '8752d95a4b2d922dd5e5a21adf4d05436d234b062ad3a8712303636300525d85',
            '6690a8b25a0aa3a67b3da40394bc1b2d41317b971be96b5e271566b9a56421dc',
        ),
    },
    ('datagen', 'mujoco'): {
        '437d908b59ba69fd57997bdacfffce999deefcc880a532397103360cf3e80500': (  # d91712f
            'b1e80b93b1f9bd0c1ecedde833f4785409528abab5ad1a55c0a5b20c72091312',
        ),
        'f99d387d3a32a7314e78c55c552d0afe1fcc73001bf1ca4b90bcf4e3ce2c3c56': (  # b37869a
            '820fa7c268641e2b88398327f8f984a52229d9d6fc27dd9b8767dca1a1ad09a7',
            '367fd00fbfbded5ea44ea76f33277f6f365e48115c902bcade0bedbba22ee6ca',
        ),
        '4b75746d8ec58a69ef2e27ba008e896de05deb7df3b70477acc197c18769c832': (  # 2960e4c
            '820fa7c268641e2b88398327f8f984a52229d9d6fc27dd9b8767dca1a1ad09a7',
            '367fd00fbfbded5ea44ea76f33277f6f365e48115c902bcade0bedbba22ee6ca',
        ),
        '7f41662db49811a126e519701da5925487432caf49406a414ce7f85851401eaf': (  # 0c63516
            'f52cf05d46ca147ef7a97c0ea72d6b6d014db552658729ec9f69a3d626af5cc5',
            '699e7a28d43536bffee0de2a93a28a04ebf175a2dedd3d752dccfe7d0ef6d05a',
        ),
        '5bd22dea800b18a3d81dfcc43d50f4543a81560860d00f21e7fd9f38cb942275': (  # 9f15eba
            '3031f5b8a3b4dfa8f8d121f80d81f481d095fe5de536987a50a96a4dba76a14c',
            '0ed1067c25e73ef105f55e7e5677f9bf57e3000890393bd321181ef2eddf8dbc',
        ),
        '9f0e144788d0e90006b4886928e433759fd60d7a461647bccc9ddfd5813edc49': (  # f3caf6c
            '6c7d6beced8414add65fb5f28749b5b6a738be0a7e94dc0eba216ae7d492be2a',
            '98aeede70bdbc3a4d0fc3ea12ca7a0a174a73343c77be479bc58cbf5940c93e0',
            'fa836dab242078c1090c3f32cf9dcc7d325949114b875a65c8a5485d9853ae88',
            '5671e15a8b775c2dde5857fdb938abafbdad7ee0925209d1714d618774e50a7f',
            '90ca6d0cfce563120c0388fe08b34e21f4604d00a26e5c5f33f263fdfbcb567a',
        ),
    },
    ('simulation_evaluation', 'isaac'): {
        '79489c91a4a67220190870fa95ff4ebf8024cb642d9a04087afed9cbde978e79': (  # d91712f
            'f355524aa05515aaaad41d62035809b7af8eb2a17fa8f04de57f15b5d92bf7df',
        ),
        '66c55f700fa7e187bd54ff65bb7f6400b59f9a030c56a9444c2eed4b2ad3cd4a': (  # b37869a
            '92bee4e1c4eb6641d777aacfbfb745b5d8bbe25085b29b9aebfd7ace0850faef',
            '19db199caec4593b654316f41ffa698db73faffa5b8631f86d21630602e690b1',
        ),
        '1e45bf4eec2cd8b96411a1dc1610540c6b8fb9b86049e8e2be466a5316fbfcf2': (  # 2960e4c
            '92bee4e1c4eb6641d777aacfbfb745b5d8bbe25085b29b9aebfd7ace0850faef',
            '19db199caec4593b654316f41ffa698db73faffa5b8631f86d21630602e690b1',
        ),
        '0a19de0a375e7c9abafe66c5bc1fd226f3a6063b5f0bf01856d7bd77051317ea': (  # 0c63516
            '9576aa7cee109460d7e2495566be0e874fc1d1851f15c181ea4d80621c05cc8c',
            '7f381ed2b9cb995382a2b2ea71e4211fc3a1e5d13f33a63888ee187de860f464',
        ),
        'a518eb0715c073bf530928cca0b7ec6bf9a7e084f5318205f24e4f8079aa8615': (  # 9f15eba
            'f56288e44077c1303a36d06b5a95b11119aa1d63e7c92e52585af9276b59f5a3',
            'a29d9f66d58b2549669832fadbfdf0268c4f1ec24b4a0f3c5803022136c5d79d',
        ),
        'caf31dc4c5548f5f4b4d8e4b2496808400dae061e3f206afd88de7e7b3c7b15c': (  # f3caf6c
            '68a55cd582f0df24c6766685ca05f7ab0d05cf0b6c57d16bd51fd56a853b17a6',
            '3898816ad51e2fdbecae1850915bbfe42b83eda3c553b76f4d54e8b8a447459e',
            'd4ddbe8886dbe66c59108ffcc4694fdda9e02cd3b4d66bad04c98603ab00ac8a',
            'd7f2ce130ede6f7c2899d4643b3d333beb4fe8cac44fe17405006c0f4a98423b',
        ),
    },
    ('simulation_evaluation', 'mujoco'): {
        '6ff362717bc52c485660bb5ad68d5c34b35833f45a73b4e4a77118d973630276': (  # d91712f
            'ec9eec44ef7a227b68770cb5b24875775ba1fe3431181c413dddec29765c15df',
        ),
        'd68949fb383be58198bfb570bb971544e7136909d6f7352465385c71f2525cc5': (  # b37869a
            '5e3a85a51b139b29c12e2896981d515e60cd612546767f161b9f995cf2de049b',
            'b6d97699ee6ab751ddde0ee93f6505952a86e43b11e13fefb5e882dfd8aa47dd',
        ),
        '60164ac1b9e71e8dbcf73548c0f91c3ce5264686c2c606ff0cab81072c93b42c': (  # 2960e4c
            '5e3a85a51b139b29c12e2896981d515e60cd612546767f161b9f995cf2de049b',
            'b6d97699ee6ab751ddde0ee93f6505952a86e43b11e13fefb5e882dfd8aa47dd',
        ),
        'a14e90a3be29d581411a24f8e25dc489313b167af2b683bf3293237a19fbe522': (  # 0c63516
            '795b8fec1c580a2f801a303477ae694ae660a0122eac59190ef1edf238db8ad8',
            '1b4d0549c53528dc7a43e25469ecfea01610d53a3d7eda6e0e710c9ded537592',
        ),
        'a2a46d2c5078a4f3efc12b6ac005b1d40e2cc1c4a0610703e6dc410241adc8f3': (  # 9f15eba
            '0c50264e5ac3e5d1a6dc958cb9e4ed7be4d4d94e5cfa35688942a1606d577019',
            '96df010de3d73ba2ec87a30d12ed4f0cf2c7ef634d0b9a6269304dba336c76ea',
        ),
        'cabccb515be634b26b1d8021085dc37fb4ddd1aba1ebbfcec4b413c9269b799b': (  # f3caf6c
            '5515f50aae544e230b18b47a41bd30f4b147306a80d53ffbb3506d87f0979ad1',
            '07954fa578e916eb34d8c48314cb69556314845c2154f08ff7fa060eb3d1c58b',
            'bd5ffd5afc8fd3895fc03450d2205556e3b45ad71540b16b2449f7f325e21ce3',
            '74c26edfe3fa1adbdb63304c46878093bc715d0333de73ac899d7b85cd8631a5',
            'c6df9b15160b02bd5b37e53478fd90548bb520cf78480902c77df0a820e90bce',
        ),
    },
    ('source', 'isaac'): {
        '644c1258b3ccdd28c520bcd75ae718bcd2f4c53b89ab04c3fc45440ae2fa4b10': (  # d91712f
            '8b50d8db747e8966dd24c789da82561553db5dadd293a30006dac6231aba40cf',
            '54f2e9d999fb656de94c02af5d2b508bc22748d6c3d8659ffc5bb62183da84a8',
        ),
        '436dbf56a22e3828d14ada9920744d2d95fac1e6887b79dd46e4d029a5018dbb': (  # b37869a
            '63347f725038ecd584f7e958dcdc17c468cc60e56f962d8d8b2b85b4adf1d95e',
            'd00d40176825783bd89c77a621f51b110305e61ac76d5df6c5863a10bd42d23a',
            'de2408ce1380215dc4985ebc0a693eacf91718967f2ca6146399d223a9e8f7df',
            '372febabf33c7864f21aaacda1d5330e91f347aae137ac5fdceba170f91da973',
        ),
        '6278a708a68063b935e899f34b4c5d70a72213149100883d45739eff7d93ab41': (  # 2960e4c
            '63347f725038ecd584f7e958dcdc17c468cc60e56f962d8d8b2b85b4adf1d95e',
            'd00d40176825783bd89c77a621f51b110305e61ac76d5df6c5863a10bd42d23a',
            'de2408ce1380215dc4985ebc0a693eacf91718967f2ca6146399d223a9e8f7df',
            '372febabf33c7864f21aaacda1d5330e91f347aae137ac5fdceba170f91da973',
        ),
        'cc6c432190584ca9f8f1e670d123dd807498e8722aee00faec2d4b8ee9221039': (  # 0c63516
            'd0579093c66e0aebbc97e5cf91fc0723ee950066dc1f9147066b1d6ad937924f',
            'cc84acfc0ec0dcc52a4296e44d88fcea7ac040504d123d1d24c30e9a5a8d423c',
            '64d9499f08945011bdfac44b6c3956cd74a6c9c409ba82df428c10652cac9f6b',
            '14af5972d655ec970a6a8fd622cdf96b01c40d19cde1f3e8a8be1d5a181d3380',
        ),
        '2e0b7b107bd03288cfe93e3a7047ea3cc556d07f5281e643194fbd4124bae206': (  # 9f15eba
            '446d585ba9bff7f928094bc35900f16e22040b839fff8656742d6c108c0462bc',
            '52cefff00dbc7a8dd4fdeb2ba7341408001ddbcd2e1d38a194df8fe0f372506b',
            '29e040409349d3b1ed8bdf2db8a47aa2eebee2d197abaa4a329aee4361cb3cb1',
            '3dbc7f9efd4dbdb67a38badeaba9c62569601866a9dec076191f7f80aeae147b',
        ),
        'c662582a6da00e7f190e198698ccf598bfdbc3fb8747490d309a0f5baa8abe71': (  # f3caf6c
            '9faf08a3acde25d78e7e5f9688a8c30a15da8d489fdfa42b8e59dd7e85a7c40c',
            '7d50403e6fbdcb2a7dce0c78ab893d704abcde3df7d2c02f5e7fb6b92e7a58fa',
            '53e941adc6a4390dd26a89040aa99084b077b7855b144d525fe16fb1db16696e',
            '198bfc34cb71b323b9c975fbd9d70aef247bb7233ae4359a35c325076c3fd5ae',
            'f6b7b575313743c9b13e6359c4c6dd3ea6deb244a49ef1430c464029aa29b474',
            '22f85f87824cf092601a6830bdd9fcd271db0066b9189394935664fbb51e7b77',
            '8e22b6a3a8b67421d3e5e6b78ffd9b0ea603dde8c46eb269798dd5c335f17f98',
            'a74c1fda79380d7219e560fe6ec00fe7f973eb73d7bc0cc5570dfec25353eb29',
        ),
    },
    ('source', 'mujoco'): {
        'cb92d552d8854dd8dbd6a48ab33c69c7ae25531c3151e9a2ac61f53f40a631b5': (  # d91712f
            '09c9aa2b36d11e32d286dc7a32b013b63a1594a6dc34d6f95c78974bd8db8db1',
            'f297a44aaae74ca551f619854c8b10a74ff10a79ec5461848706a40b3d2ee191',
        ),
        '7085a84034904d75501dcd1418edaec30361705b11ff03b2623972107b7de984': (  # b37869a
            '717c1991e679fae530808aee7b3a3f100e38f1681333858bea1b25dc91000dca',
            '47491743990fe49ce7a7f7313d3333e96d0d88db4636243d8b41f6e3b7d573ba',
            'd0ab21d6fc2d5df7dc7f79e0ab24a327af3248f36c20c9c88b51dbe523766328',
            '0a2e5f7ab522d550a0308636561d13cda9419cebe34f884005827f54aa20b3bc',
        ),
        'bd143bcf3ff0813d6996b2693bcc5b116f7ded6cec7dbc950037218419d99960': (  # 2960e4c
            '717c1991e679fae530808aee7b3a3f100e38f1681333858bea1b25dc91000dca',
            '47491743990fe49ce7a7f7313d3333e96d0d88db4636243d8b41f6e3b7d573ba',
            'd0ab21d6fc2d5df7dc7f79e0ab24a327af3248f36c20c9c88b51dbe523766328',
            '0a2e5f7ab522d550a0308636561d13cda9419cebe34f884005827f54aa20b3bc',
        ),
        '5f26ea10a2a402cb391df2bea5978b03a46cf0373b5fce36cb973c8ba7460a65': (  # 0c63516
            '0546ac8aa46e93edfb50b2648af819c60324cd91be5c5a8518d961dd50973d9c',
            '6168a37e69b9a8e7cccb673c7437ad7161fdac6d68c65e0edb627ce4f9c171f7',
            '237409d47800e9a1438315b6d50b1dde6175363754041de5b1a5928ebf086b7c',
            '5331098da1245fb205c7d350eb156a3ec40b4b2fb5c2e639ac4c5ca98ac2046d',
        ),
        'a5d291125656f8f24b0f52339d86be6d6cbd2e3c3650e569a5fa83fd0ba313f1': (  # 9f15eba
            '7f3124ad25d504a5ff706f4acb6c06f8278ce28c1d8c2a1f983acf8df515f5d5',
            'd4f66c7604b61a7026af5654609be3c778e86de0cb036ebbcb240a391723e44a',
            '65e3fc3719df51ac821641ed01549d1538550bbdec966a99228c9f2af1f0e61c',
            'bcced1401a3cde9f640fb43c5a9b28b35b1341ee3fc7d14ad1896f5a65738a84',
        ),
        'c60abcad5dcef8a8e4c38ffff71130d1c154892f2c08ed739ef74a01feac7a53': (  # f3caf6c
            'fa12b20e890917985f9b3267995e48decbe0df33e381c65addb64bb855ebf588',
            '0fc4cb09d58e725c51ee4f5bc250a407d6ad5cfa94a0f1c2bed8aa9f093c4d90',
            '765372f13e22f0e6e40b354f19050a2c0a01d9d03ea39e4db4eed3af2c459869',
            'e48852b86a786fd9083e21467ea4b3b10024e80b5041f92c7cf6c8d66d2976fc',
            'ae4509b43d058618e256612fc3bb4b3e3b91f454f5a65bb4e9f94530891b479c',
            'f95bc5912581a6245513feac4e167a715216989528bf7a6a285cd9dd30dbd5d6',
            '10d801b5aac743fa6398ce8667b46037065f576bf8ee057c4a8b6bc9716490ac',
            '8c0c94a193e72444586c9efc6d3a3b1fba33f6fe68e633aebc6fbfefdcd7bdfc',
            '715800e1f99d00e587fe3914d00cfb5a3b122c00576cb5388b0fdc2b4134d03b',
            'f81b82ba27304f1a12ca01fb8cf459950c19b3949eef34fc7afe48a7e5152755',
        ),
    },
}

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


# Exact producer and metadata changes audited in P2-05.
_DATA_LAYER_REFACTOR = {
    'robot_learning_workbench/data/control_contract.py': (
        None,
        '185f5f3f24c0f5d6e22bb9ab6415d1b0867d51ba547a28fdebe9c9706ebac68f',
    ),
    'robot_learning_workbench/data/curation.py': (
        '7dc501f19dde7e5c0346430c6cfd54378afda960d3f1949a3df1521c20154b8a',
        'f925555bd6e84ca83ec6b2dfc247f2620a8ba11a2f29111c0b90a4ea77d4af1e',
    ),
    'robot_learning_workbench/data/episode_arrays.py': (
        None,
        '4858d4c0792ec502d2324dca72f40652b322fb6ee12bb2da2d84e8c327e0166e',
    ),
    'robot_learning_workbench/data/io_primitives.py': (
        None,
        '8ae5bc613a6f3950646c610382a4552ba24e9e0c55196e6f962ab12c97178dcb',
    ),
    'robot_learning_workbench/data/lerobot.py': (
        'e3f563fac18c435add16fb1908128b9060700e0038bcb3f7aacbb4504bf4388f',
        '1c9383202a02ad68247b9843629318654bf768f185152a37f55c989207b98716',
    ),
    'robot_learning_workbench/data/lineage.py': (
        '0a5e26566819fc102b29e2757a96199e9f5227537a33f3f8f44a7f4ad1f787a2',
        '21455db352ece5f2152474df5adaecd4cab788dce5ffae93682a100b0a192317',
    ),
    'robot_learning_workbench/data/native.py': (
        '3b089c3ab9d872f7d1d6ce6442684f786c15bc2014214497932dc6e281a93626',
        'b82a85c1030bfe37283b4e3d9f6d3062ab3c1b2c6902ebcf0de9b1587c174323',
    ),
    'robot_learning_workbench/data/publication.py': (
        '4b6e7b230dc5c4a9a1686d4453c8b099230d1825535c47c00a0327dc26580fe4',
        'b5b302cc57e1f5a808cc304759d933b9abfd0fa620c030f2aa602ebf137637b1',
    ),
    'robot_learning_workbench/data/real_evaluation.py': (
        '32e4285c6591417007404dceadebb640da48343b834f0e58738a604ea63b5c9a',
        'efe24b72ebcf16155db286e6c200dc2556800aae8eefc91ac857e8378d3a7e6d',
    ),
    'robot_learning_workbench/data/recording.py': (
        'ec554691f788eab8afa52a04662993d2e980554b23f98a110eec3f4ed9c63738',
        '89a0e9c6b3cf8f82eba9efa5b7777aa02c42bdf53fd5bcf9ccec1fb017133f0c',
    ),
    'robot_learning_workbench/data/video.py': (
        'ecba7e6a5426504f5f46d82b6c8511fb08a2c74bbeeeddfb61b36ca65a6bd2e9',
        'e3c876e72ca17410633647c798298eda08c81b977c7c1e19d956775eca0f2f41',
    ),
    'robot_learning_workbench/data/video_io.py': (
        None,
        '9f4a95c36fa79dd354a23b719f4a8ed3cf1c777a0185385e8aa1c2d417969567',
    ),
    'robot_learning_workbench/engines/isaac/datagen.py': (
        '1fd47aba489e4cea039fd45b1370180722d7ae7695b9a35fa633d995bbd9bddf',
        'ad4606cf38d7ef1f89430a59dd9da41943fe2105abb2687613de94c0c1db7dec',
    ),
    'robot_learning_workbench/engines/mujoco/datagen.py': (
        'c12538863a426bbdf7b856545fe915d5e609f249da3bc1aea787a1b84a7ee37e',
        '39f8118cd6f3fbce7781886938746d31496acd5aef381f076b340f0d7950cd20',
    ),
    'robot_learning_workbench/learning/policy.py': (
        'e8e7ec1ba6e7ede149fa1253b9e282e0a970f485c027b42671e4aad2861336a6',
        'dd61036712ffd4ce7af31de010deeffb8bef22229cc8e131063ba143f1021565',
    ),
    'robot_learning_workbench/learning/smol_compat.py': (
        '924ba710f6500f83957d94c5693f4d793355d03e1adfa600ffe24c219dc98c8c',
        '76d982afe9020afb7cd5527511c4a8b2b48f30b4cde03fe04883541159b587a5',
    ),
    'robot_learning_workbench/learning/train.py': (
        'd3a85362c17de8c0f61314722f96c12bd5c9b2053c6fa4c647d1deb9a83db5a0',
        '64de1f1f5afb087fab9518dcbd984c49b4b76caece29932758f10aebcbe71c03',
    ),
    'robot_learning_workbench/recipe.py': (
        'b742a0a93a2ac38116b57fec2f881b4d36b1853ba5da64fc6179eacaa9ee8249',
        '853ebe75b528d3450c668c92e7fbe94a5bd6d4cf0113c064314505f0e49915b2',
    ),
    'robot_learning_workbench/robot/live.py': (
        '697e4569654db6f83adb9a80bbcd9c1afde04ce1041fe4d4aab917f3a60e80b1',
        '6005068bd38d4f09463d665c5ed15fac9d6876127d058b19bf383cc14d795378',
    ),
    'robot_learning_workbench/robot/offline.py': (
        '0331f4910dade47a216a2e1259cc87f42a054ba81e62a4656b910c4db39d9d42',
        '0df5f3bb4e5fc1b10865c21368a20b3ea5d294af3322efa0c61d24ee2b31336d',
    ),
}
