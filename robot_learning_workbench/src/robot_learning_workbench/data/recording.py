"""Pre-step recording and recorded-input contracts shared by concrete engines."""
import hashlib
import struct
from pathlib import Path
import numpy as np
from scipy.spatial.transform import Rotation
from ..robot.calibration import JOINTS


class ExpertControlDigest:
    """Ordered applied steps, including policy ticks. v1 uses little-endian u64, bool and 12 float64s."""

    def __init__(self, episode_id, expert_round):
        self._hash = hashlib.sha256(f'expert-controls/1\0{episode_id}\0{expert_round}\0'.encode())

    def update(self, tick, expert, requested, applied):
        self._hash.update(struct.pack('<Q?12d', tick, expert, *requested, *applied))

    def record(self):
        return {'version': 1, 'sha256': self._hash.hexdigest()}


def policy_joint_contract():
    """Absolute six-joint model radians at the policy boundary."""
    return dict(
        joint_order=list(JOINTS),
        observation={'source': 'obs/policy/joint_pos', 'phase': 'pre_step',
                     'meaning': 'measured_model_joint_position', 'units': ['rad']*6},
        action={'source': 'joint_targets', 'phase': 'command_for_step_t',
                'meaning': 'absolute_model_joint_position_target', 'units': ['rad']*6},
    )


def pose7(matrix):
    q=Rotation.from_matrix(matrix[:3,:3]).as_quat()
    return np.r_[matrix[:3,3],q[[3,0,1,2]]]



def record_frame(episode,sample,target_pose,target,*,time_s,requested=None,signals=None,base=None,previous_pose=None,command_requested=None,command_limits=None):
    """Record pre-step arrays in original B02 names/dtypes, never post-step state."""
    import torch
    def add(key,value):episode.add(key,torch.from_numpy(np.array(value,copy=True)))
    previous=sample['eef_pose'] if previous_pose is None else previous_pose
    action=np.r_[target_pose[:3,3]-previous[:3,3],Rotation.from_matrix(target_pose[:3,:3]@previous[:3,:3].T).as_rotvec(),target[5]]
    add('actions',action);add('joint_targets',target);add('action_timestamp',np.float64(time_s))
    if command_requested is not None:
        from ..robot.control import checked_target
        info={};payload=checked_target(command_requested,limits=command_limits,applied_dtype=np.asarray(target).dtype,diagnostics=info)
        if not np.array_equal(payload,target):raise ValueError('Recorded command must equal actual native payload')
        add('commands/requested_joint_rad',command_requested);add('commands/applied_joint_rad',target)
        add('commands/saturation_mask',np.asarray(info['saturation_mask'],dtype=np.bool_))
        add('commands/saturation_delta_rad',np.asarray(info['delta_rad'],dtype=np.float64))
    add('obs/timestamp',np.array([time_s],dtype=np.float64));add('obs/policy/joint_pos',sample['joint_positions'])
    if 'joint_velocities' in sample:
        add('obs/policy/joint_vel',sample['joint_velocities'])
    add('obs/policy/ee_state',pose7(sample['eef_pose']))
    add('obs/datagen_info/eef_pose/tool0',sample['eef_pose'].astype(np.float32))
    add('obs/datagen_info/target_eef_pose/tool0',target_pose.astype(np.float32))
    for name,pose in sample['object_poses'].items():
        add('obs/datagen_info/object_pose/'+name,pose.astype(np.float32))
        if base is not None:add('obs/object_poses/'+name,pose7(base@pose))
    for camera in ('side','wrist'):add('obs/camera_timestamps/'+camera,np.float64(time_s))
    if requested is not None:
        add('collection/requested_action',requested)
        add('collection/state',collection_coordinates(sample['joint_positions']))
        add('collection/action',collection_coordinates(target))
    for name,value in (signals or {}).items():
        add('obs/events/'+name,np.array([value],dtype=np.uint8))
        add('obs/datagen_info/subtask_term_signals/'+name,np.array([value],dtype=np.uint8))



def add_initial(episode,initial):
    import torch
    def tensors(value):return {k:tensors(v) if isinstance(v,dict) else torch.from_numpy(np.array(v,copy=True)) for k,v in value.items()}
    episode.data['initial_state']=tensors(initial)



def collection_coordinates(model_rad):
    """Project to the legacy viewer's gripper fraction without changing model radians."""
    from ..robot.calibration import LEGACY_MAPPER
    q=np.array(model_rad,dtype=np.float64,copy=True)
    if q.shape!=(6,) or not np.isfinite(q).all():raise ValueError('Six finite model joints required')
    closed=LEGACY_MAPPER.gripper_zero_offset_rad;opened=closed+100*LEGACY_MAPPER.gripper_rad_per_percent
    q[5]=(q[5]-closed)/(opened-closed)
    q[5]=np.clip(q[5],0,1)
    return q.astype(np.float32)



def command_summary(episode):
    """Small executed-command statistics, never a copy of bulk action arrays."""
    values=episode.data.get('commands',{})
    if 'saturation_mask' not in values:return {'steps':0,'saturated_steps':0,'joint_events':0,'max_abs_delta_rad':0.}
    def array(value):return np.stack([v.cpu().numpy() for v in value]) if isinstance(value,list) else value.cpu().numpy()
    mask=array(values['saturation_mask']);delta=array(values['saturation_delta_rad'])
    from ..robot.calibration import JOINTS
    return {'steps':len(mask),'saturated_steps':int(mask.any(axis=1).sum()),'joint_events':int(mask.sum()),
            'per_joint_counts':dict(zip(JOINTS,mask.sum(axis=0).astype(int).tolist())),
            'max_abs_delta_rad':float(np.max(np.abs(delta[mask]))) if mask.any() else 0.}



def recorded_initial(episode):
    """Original Source initial tensors, never Annotation's re-saved initial."""
    def array(value):return {k:array(v) for k,v in value.items()} if isinstance(value,dict) else value.detach().cpu().numpy().copy()
    return array(episode.data['initial_state'])



def validate_recording(recording):
    required=dict(joint_order=list(JOINTS),units='m_rad_s',pose_frame='robot_base',observation_phase='pre_step',task_phase='post_step',fps=30,resolution=[640,480])
    if any(recording.get(k)!=v for k,v in required.items()):
        raise ValueError('Source joint order/unit/frame/phase/camera contract missing or incompatible')



def validate_source_stream_count(*, live, available, requested):
    if live and requested != 1:
        raise ValueError(f'Multi-env Source requires independent recorded streams; no Leader broadcast. '
                         f'실시간 조작은 환경 1개만 가능합니다. num_envs={requested} → 1로 설정하세요.')
    if not live and available < requested:
        raise ValueError(f'Multi-env Source needs at least env_num explicit Source streams. '
                         f'사용 가능한 기록 {available}개 / 요청 {requested}개. ' +
                         (f'num_envs를 {available} 이하로 설정하세요.' if available else '비어 있지 않은 Source를 선택하세요.'))


def validate_source_ranges(catalog):
    trimmed = [str(getattr(ep, 'episode_id', i)) for i, ep in enumerate(catalog.episodes)
               if ep.start or ep.stop not in (None, ep.num_frames)]
    if trimmed:
        raise ValueError('Annotation requires complete Source episodes and original initial state; '
                         'use a numerical Source stream to collect a new episode from a trim. '
                         '잘린 회차를 제외하거나 다시 수집하세요. ' + ', '.join(trimmed))


GRASP_OFFSET = (0, 10)


def generation_issue(row, signal, name='grasp', offsets=GRASP_OFFSET, place_min=0):
    if row.start or row.stop not in (None, row.num_frames):
        return 'Mimic needs complete annotated Episode boundaries · 잘린 회차'
    raw = np.asarray(signal)
    values = raw.reshape(-1)
    if raw.shape not in ((row.num_frames,), (row.num_frames, 1)) or len(values) < 2:
        return f'{name} 신호 누락 또는 길이 불일치 ({len(values)}/{row.num_frames})'
    if (values[0] != 0 or values[-1] != 1 or not np.all((values == 0) | (values == 1))
            or np.any(values[1:] < values[:-1])):
        return f'{name} 마커 순서 오류 · 0에서 1로 한 번 전환해야 합니다.'
    end = int(np.argmax(values)) + 1  # The marked frame belongs to the first subtask.
    limit = row.num_frames + place_min
    maximum = limit - end - 1
    if offsets[1] > maximum:
        hint = f'{end} + {maximum} < {limit}' if maximum >= 0 else '남은 프레임 없음'
        return f'Mimic 생성 부적합 · {name}={end-1} · offset {offsets} · 최대 허용 {hint}.'


def validate_generation_episodes(catalog, config=None, *, read_episode=None):
    """Prepare checks only signal arrays. Engine reuse checks the actual pool and offsets."""
    from .native import episode_group

    if not catalog.episodes:
        raise ValueError('생성할 시연이 0개입니다. 성공한 Annotation 회차를 선택하세요.')
    name, offsets, place_min = 'grasp', GRASP_OFFSET, 0
    if config is not None:
        grasp, place = config.subtask_configs['tool0']
        name, offsets = grasp.subtask_term_signal, grasp.subtask_term_offset_range
        place_min = place.subtask_term_offset_range[0]
    issues, records = [], []
    for row in catalog.episodes:
        signal = ()
        if row.start == 0 and row.stop in (None, row.num_frames):
            if read_episode is None:
                with episode_group(row) as group:
                    if group is not None:
                        signal = np.asarray(group.get('obs/datagen_info/subtask_term_signals/' + name, ()))
            else:
                episode = read_episode(row)
                records.append((row.episode_id, episode))
                info = episode.data.get('obs', {}).get('datagen_info', {})
                signal = info.get('subtask_term_signals', {}).get(name, ())
        if issue := generation_issue(row, signal, name, offsets, place_min):
            issues.append(f'{row.episode_id}: {issue}')
    if issues:
        raise ValueError(' / '.join(issues) + f' · 사용 가능 {len(catalog.episodes)-len(issues)}/{len(catalog.episodes)}. '
                         '작업 판정은 유지됩니다. Dataset 편집에서 해당 회차를 제외한 선택본을 저장하거나 다시 수집하세요.')
    return records


def replay_settings(plan,catalog):
    """Cross-engine replay uses canonical measured state and explicit engine config.

    This permits trying a replay; it never asserts equivalent physics or Task success.
    """
    from ..recipe import _plain
    validate_recording(catalog.execution.get('recording',{}))
    expected=_plain(plan.scene_identity)
    if catalog.execution.get('scene_identity')!=expected:raise ValueError('Replay Scene differs from recorded Scene; select the matching package or explicitly transform the dataset')
    same=catalog.execution.get('engine')==plan.engine
    if not same and 'engine_config'not in plan.input_documents:raise ValueError('Cross-engine replay needs inputs.engine_config for the selected engine; recorded engine settings are not portable')
    if same and 'engine_config'not in plan.input_documents:return catalog.execution.get('model_config')
    settings=_plain(plan.input_documents['engine_config'])
    settings['active_object_ids']=list(catalog.execution['active_objects'])
    recorded=catalog.execution.get('model_config',{})
    if same and 'object_ids'in recorded:settings['object_ids']=_plain(recorded['object_ids'])
    return settings


def validate_datagen_annotation(engine, catalog):
    """DataGen must inherit the Physics used to validate the demonstrations."""
    from ..recipe import _fail

    if catalog.execution.get('stage') != 'annotation':
        _fail('inputs.dataset', '02 Annotation 결과 폴더를 선택하세요.', code='INPUT_CONFLICT')
    recorded_engine = catalog.execution.get('engine')
    if recorded_engine != engine:
        names = {'isaac': 'isaaclab', 'mujoco': 'mujoco'}
        selected = names[engine]
        recorded = names.get(recorded_engine) if isinstance(recorded_engine, str) else None
        if recorded is None:
            _fail('inputs.dataset', f'Annotation 엔진을 확인할 수 없습니다. 02 Annotation에서 engine: {selected}로 다시 생성하세요.',
                  code='INPUT_CONFLICT')
        _fail('inputs.dataset', f'{catalog.root.name}의 Annotation은 engine: {recorded}로 생성됐습니다. '
              f'이 Dataset을 사용하려면 Datagen도 engine: {recorded}로 설정하세요. '
              f'engine: {selected}를 사용하려면 02 Annotation을 같은 엔진으로 재생한 결과를 선택하세요.',
              code='INPUT_CONFLICT')


def datagen_settings(plan,catalog,*,resolve=None):
    """Use Annotation settings and reject a conflicting explicit declaration.

    Both the UI's input preparation and the engine runner call this through
    load_inputs, before selecting demonstrations or creating an environment.
    """
    from collections.abc import Mapping
    from ..recipe import _plain,_fail
    recorded=catalog.execution.get('model_config')
    if not isinstance(recorded,Mapping)or not recorded:
        _fail('inputs.dataset.model_config','Annotation에 기록된 엔진 설정이 없습니다. 새 설정으로 대신 실행할 수 없습니다.',code='INPUT_CONFLICT')
    if resolve is None:
        # Preserve the two-argument API for callers outside the engine runners.
        from ..engines import datagen_config_resolver

        resolve=datagen_config_resolver(plan.engine)
    active=tuple(catalog.execution.get('active_objects',()))
    if (tuple(recorded.get('active_object_ids',()))!=active or len(set(active))!=len(active)
            or not set(plan.object_order)<=set(active) or not set(active)<=plan.scene.scene['objects'].keys()):
        _fail('inputs.dataset.active_objects','Recorded active objects conflict with the model or requested objects',code='INPUT_CONFLICT')
    inherited=resolve(plan,recorded)
    if 'engine_config'not in plan.input_documents:return inherited

    def comparable(settings):
        values=_plain(settings)
        if plan.engine=='isaac':
            values.setdefault('object_physics',{})
            q=values.get('initial_joint_rad')
            if isinstance(q,list)and len(q)==len(JOINTS):values['initial_joint_rad']=dict(zip(JOINTS,q))
        return values

    def differences(left,right,path=''):
        if isinstance(left,dict)and isinstance(right,dict):
            for key in sorted(left.keys()|right.keys()):
                name=path+'.'+key if path else key
                if key not in left or key not in right:yield name
                else:yield from differences(left[key],right[key],name)
        elif left!=right:yield path

    try:declared=resolve(plan)
    except (ValueError,TypeError,KeyError)as error:
        _fail('inputs.engine_config','엔진 설정을 해석할 수 없습니다: '+str(error),code='INPUT_CONFLICT')
    changed=list(differences(comparable(inherited),comparable(declared)))
    if changed:
        _fail('inputs.engine_config','Annotation에 기록된 설정과 다릅니다: '+', '.join(changed)+'. DataGen은 Annotation 설정을 계승합니다. 별도 engine_config를 제거하거나 같은 설정을 지정하세요.',code='INPUT_CONFLICT')
    return inherited


def record_metrics(episode,results,phase):
    """Store declared numeric metrics in the existing Native tensor tree."""
    import torch
    for role,payload in results.items():
        for name,value in(payload.items()if isinstance(payload,dict)else(('value',payload),)):
            array=np.asarray(value)
            if array.dtype.kind not in'bifu'or not np.isfinite(array).all():raise ValueError(role+'.'+name+': metrics must return finite numeric values')
            episode.add('metrics/'+phase+'/'+role+'/'+name,torch.from_numpy(np.array(array,copy=True)))
