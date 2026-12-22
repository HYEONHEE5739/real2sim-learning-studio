"""Synchronized Teleop MP4 recording and read-only verification of its evidence."""
from contextlib import ExitStack, closing
from datetime import datetime
import os
import queue
import threading
from collections import Counter
from pathlib import Path
import time

import numpy as np

from scene_contract.so101 import JOINTS, PrecisionMapper, joint_angle
from scene_contract.calibration_set import read_set, follower_setup
from ..data.io_primitives import atomic_json, decode_json, plain


def _paths(plan):
    inputs = plan.resolved_inputs
    return dict(configuration=str(inputs['calibration_set']['configuration']), **{k:str(inputs[k]['path']) for k in (
        'scene','robot_model','device_profile','calibration_profile',
        'camera_config')})


def _mapping(paths):
    from real2sim_builder.files import read
    from .sdk_calibration import require_recovered
    cfg = Path(paths['configuration']).resolve()
    data = read(cfg)
    if data['execution']['device_source'] != 'hardware':
        raise ValueError('Sim / Real 오차 보정 · 실물 Follower 설정이 필요합니다.')
    for key in ('device_profile','robot_model','calibration_profile','camera_config'):
        expected = data['calibration_set']['path'] if key == 'calibration_profile' and 'calibration_set' in data else data['inputs'][key]
        if (cfg.parent/expected).resolve() != Path(paths[key]).resolve():
            raise ValueError('Selected device configuration changed: '+key)
    selected = read_set(cfg, roles=('follower',), cameras=True)
    if not selected or 'follower' not in selected['roles']:
        raise ValueError('Sim / Real 오차 보정 녹화에는 새 Follower 보정본이 필요합니다.')
    spec = read(paths['device_profile'])
    require_recovered(cfg.parents[2], spec)
    from real2sim_builder.device_calibration import portable_mapping
    mapping = PrecisionMapper(selected['roles']['follower']['profile']).metadata()
    return portable_mapping(mapping), follower_setup(cfg, selected)


def _check_camera(settings, grid):
    if ([settings.get('width'),settings.get('height')] != [640,480] or settings.get('fps') != 30
            or list(grid['resolution']) != [640,480]
            or any(k in settings and not np.array_equal(settings[k], grid[k]) for k in ('K','distortion'))):
        raise ValueError('카메라 설정과 Scene 원본 격자가 다릅니다. 렌즈와 해상도를 확인하세요.')


def _check_rig(package, paths):
    from .effective_profile import scene_geometry
    from real2sim_builder.files import read
    cameras = read(paths['camera_config'])['cameras']
    geometry = scene_geometry(package)
    for name, grid in geometry['cameras'].items():
        _check_camera(cameras[name], dict(resolution=grid['resolution'], K=grid['raw_K'],
                                         distortion=grid['raw_distortion']))
    return geometry


_TELEOP_STREAMS = ('side', 'sim_side', 'wrist', 'sim_wrist')
_SIGNAL_TIMEOUT_NS = 5_000_000_000


def recording_blocker(bound, snapshot, selected, *, isaac_scene=None):
    if snapshot:
        return '정밀 정합용 녹화는 영상 보정이 없는 초기 Scene에서 시작하세요.'
    if not selected or plain(bound) != plain(selected):
        return '초기 Scene과 같은 하드웨어 캘리브레이션을 선택하세요.'
    if isaac_scene is not None:
        from real2sim_builder.project import Project
        from scene_contract.package import execution_profile
        from ..scene_preparation import resolve_registered_pose
        try:
            project = Project(Path(isaac_scene).parents[2], read_only=True)
            _, path = resolve_registered_pose(project, isaac_scene, 'mujoco')
            settings = Path(isaac_scene).with_name('execution_profiles.json')
            if (project.root/path).resolve() != settings:
                raise ValueError('등록된 Pose 설정과 Scene 폴더가 다릅니다.')
            execution_profile(settings, 'mujoco', 'pose')
        except (OSError, ValueError, KeyError) as error:
            return f'정합 녹화에는 MuJoCo Pose도 필요합니다 · {error}'
    return ''


def _timing(packet, start, t, previous):
    if packet is None or previous and packet['sequence'] == previous['sequence']:
        return None
    camera_start, stamp = (packet[k]['monotonic_ns'] for k in ('read_start', 'read_end'))
    row = dict(sequence=packet['sequence'], position_start_ns=start, position_ns=t,
               camera_start_ns=camera_start, camera_ns=stamp)
    if (any(type(n) is not int or n < 0 for n in row.values())
            or start > t or not camera_start <= stamp <= t
            or previous and any(row[k] <= previous[k] for k in ('sequence','position_ns','camera_ns'))):
        raise ValueError('카메라 또는 관절 읽기 시간이 역행했습니다.')
    if t - stamp > 50_000_000:
        return None
    return row


class TeleopRecording:
    """Match existing live render IDs to the measured sample and its camera packets.
    The only consumer writes whole pairs, never acquiring a device or rendering.
    """
    def __init__(self, plan, *, clock=time.monotonic_ns):
        from scene_contract.effective_calibration import scene_correction

        if ('calibration_set' not in plan.resolved_inputs or
                {'device_effective_calibration','effective_calibration'} & plan.resolved_inputs.keys()):
            raise ValueError('하드웨어 캘리브레이션을 선택하고 Real/Sim 보정을 끈 뒤 다시 연결하세요.')
        self.paths = _paths(plan)
        self.mapping, self.setup = _mapping(self.paths)
        reason = recording_blocker(plan.scene.scene['validation'].get('follower_setup'),
                                   scene_correction(plan.scene.files), self.setup,
                                   isaac_scene=self.paths['scene'] if plan.engine != 'mujoco' else None)
        if reason:
            raise ValueError(reason)
        self.geometry = _check_rig(plan.scene, self.paths)
        stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')[:-3]
        self.folder = Path(self.paths['configuration']).parents[2]/'recordings'/stamp
        self.stop = None
        self.pending = {}
        self.drops = Counter()
        self.previous = {}
        self.frames = []
        self.queue = queue.Queue(maxsize=6)
        self.clock = clock
        self.start = self.last = self.next_frame = clock()
        self.status = 'recording'
        self.analysis_hint = ''
        self.error = ''
        self.worker = threading.Thread(target=self._save, args=(plan,), name='p2-pairs')
        self.worker.start()

    def capture(self, request, feedback, packets, control, renderer):
        if self.status != 'recording':
            return
        now = self.clock()
        if now - self.last > _SIGNAL_TIMEOUT_NS:
            self.finish('incomplete','Side·Wrist 영상과 관절값 동기화 또는 렌더 지연이 5초를 넘었습니다.')
            return
        if request and feedback['timestamp_ns'] >= self.start:
            if len(self.pending) >= 6:
                self.pending.pop(next(iter(self.pending)))
                self.drops['render_overrun'] += 1
            self.pending[request] = feedback, packets, control
        live = renderer.last_live
        match = self.pending.pop(live['id'],None) if live else None
        if not match:
            return
        feedback, packets, control = match
        start, end = (feedback['feedback_interval'][k]['monotonic_ns'] for k in ('start','end'))
        if end < self.next_frame:
            return
        images, times = [], {}
        for name in _TELEOP_STREAMS[::2]:
            packet = packets.get(name)
            row = _timing(packet,start,end,self.previous.get(name))
            if not row or row['camera_ns'] < self.start:
                self.drops[name+'_missing_duplicate_or_late'] += 1
                return
            times[name] = row
            images.extend((packet['rgb'], renderer.last_live_images[name]))
        self.previous.update(times)
        measured = feedback['q_measured']
        applied = live['applied_sim_joint_rad']
        if len(applied)!=6 or not np.allclose(applied, measured, atol=1e-6, rtol=0):
            raise ValueError('실측 자세와 보정 전 Sim 자세가 다릅니다.')
        row = dict(times['side'], pair_id=live['generation'], q=list(measured), raw=dict(feedback['raw']),
                   sim_q=list(applied), skew_ms=(end-times['side']['camera_ns'])/1e6,
                   state='TELEOP_ACTIVE', render_id=live['id'])
        row['wrist'] = times['wrist']
        if control and control.get('feedback_interval') == feedback['feedback_interval']:
            row['control'] = {k:control[k] for k in ('requested_model_rad','applied_model_rad','command_sent') if k in control}
        try:
            self.queue.put_nowait((row, [image.copy() for image in images]))
            self.last = now
            self.next_frame = self.start+((end-self.start)//100_000_000+1)*100_000_000
        except queue.Full:
            self.drops['storage_busy'] += 1

    def finish(self, status, error=''):
        if self.status == 'recording':
            self.drops['unfinished_render'] += len(self.pending)
            self.pending.clear()
            self.stop = self.clock()
            if status == 'completed' and self.stop - self.last > _SIGNAL_TIMEOUT_NS:
                status, error = 'incomplete', '동기화된 영상과 관절값이 5초 이상 중단되었습니다.'
            self.error = error
            self.elapsed = (self.stop-self.start)/1e9
            self.result = status
            self.status = 'saving'

    def progress(self):
        return dict(status=self.status, count=len(self.frames), dropped=sum(self.drops.values()),
                    seconds=((self.clock() if self.stop is None else self.stop)-self.start)/1e9,error=self.error,
                    analysis_hint=self.analysis_hint, folder='' if self.worker.is_alive() else str(self.folder))

    def _save(self, plan):
        from ..data.video import AsyncVideoWriter
        folder, paths = self.folder, self.paths
        report = dict(schema='p2-video/1',session_id=folder.name,status='incomplete',
                      paths={'scene':os.path.relpath(paths['scene'],folder)},
                      mapping=self.mapping, follower_setup=self.setup, geometry=self.geometry,
                      frames=self.frames, joints=list(JOINTS), started_ns=time.time_ns(),
                      units=dict(raw='counts',q='real_model_rad',sim_q='model_rad'),
                      source='teleop', video_fps=10, streams=list(_TELEOP_STREAMS),
                      start_monotonic_ns=self.start, scene=dict(plan.scene_identity),
                      exposure='host read completion only; exposure instant unknown')
        destination = folder/'session-report.json'
        try:
            if folder.parent.resolve()!=folder.parent:
                raise ValueError('녹화 상위 폴더가 작업공간을 벗어났습니다.')
            folder.parent.mkdir(exist_ok=True)
            try:
                folder.mkdir()
            except FileExistsError as exc:
                raise ValueError(f'이미 있는 녹화 경로입니다 · {folder}') from exc
            identity = folder.stat()
            def check_folder():
                if folder.resolve()!=folder or not os.path.samestat(identity,folder.stat()):
                    raise ValueError('녹화 폴더가 교체되었습니다.')
            atomic_json(destination,report)
            with ExitStack() as stack:
                check_folder()
                writers = [stack.enter_context(closing(AsyncVideoWriter(folder/(name+'.mp4'),fps=10)))
                           for name in _TELEOP_STREAMS]
                while self.status == 'recording' or not self.queue.empty():
                    try:
                        row, images = self.queue.get(timeout=.05)
                    except queue.Empty:
                        continue
                    check_folder()
                    for writer, image in zip(writers, images, strict=True):
                        writer.write(image,preview=False)
                    # One index per complete Side/Wrist + Sim bundle.
                    row['wrist']['frame'] = len(self.frames)
                    self.frames.append(dict(row,frame=len(self.frames)))
            check_folder()
            report.update(stop_monotonic_ns=self.stop,duration_s=self.elapsed,dropped=dict(self.drops),error=self.error)
            if self.result == 'completed':
                if not self.frames:
                    raise ValueError('저장된 영상 쌍이 없습니다.')
                report['videos'] = [name+'.mp4' for name in _TELEOP_STREAMS]
                metrics = {'side.mp4':{}, 'wrist.mp4':{}}
                for name in report['videos']:
                    _decode(folder/name, (), len(self.frames), quality=metrics.get(name))
                quality = [list(map(min, metrics['side.mp4'][i], metrics['wrist.mp4'][i]))
                           for i in range(len(self.frames))]
                report['quality'] = quality
                # The MP4s are complete even if this take cannot support a fit.
                try:
                    _samples(self.frames, quality=quality, excluded={}, start_ns=self.start, stop_ns=self.stop)
                except ValueError as exc:
                    self.analysis_hint = f'분석 보류 · {exc} · 다시 녹화하세요.'
                else:
                    self.analysis_hint = '표본·자세 충족 · 화질과 가림은 분석 전 확인하세요.'
                report['analysis_hint'] = self.analysis_hint
            check_folder()
            atomic_json(destination,dict(report,status=self.result))
            self.status = self.result
        except Exception as exc:
            if self.stop is None:
                self.stop = self.clock()
            self.error = str(exc)
            self.status = 'incomplete'
            if 'identity' in locals() and folder.resolve()==folder and folder.is_dir() and os.path.samestat(identity,folder.stat()):
                atomic_json(destination,dict(report,error=self.error,dropped=dict(self.drops)))


def _verified(folder):
    report = folder/'session-report.json'
    data = decode_json(report.read_bytes())
    if data.get('status') != 'completed' or not data.get('session_id'):
        raise ValueError('불완전하거나 다른 녹화입니다. 완료된 녹화를 선택하세요.')
    if data.get('source') != 'teleop' or tuple(data.get('streams', ())) != _TELEOP_STREAMS:
        raise ValueError('Side·Wrist와 Sim 네 채널의 Teleop 녹화를 선택하세요.')
    videos = [name+'.mp4' for name in _TELEOP_STREAMS]
    start, stop = data.get('start_monotonic_ns'), data.get('stop_monotonic_ns')
    if (type(start) is not int or type(stop) is not int or not 0 <= start < stop
            or data.get('duration_s') != (stop-start)/1e9
            or data.get('video_fps')!=10 or not data.get('frames')):
        raise ValueError('Teleop 녹화 시작·종료 시각과 저장된 영상을 확인하세요.')
    scene = Path(data['paths']['scene'])
    if scene.is_absolute():
        raise ValueError('녹화 폴더 기준 Scene 상대 경로가 필요합니다.')
    scene = (folder/scene).resolve()
    data['paths'] = {'scene': str(scene)}
    if (any((folder/n).is_symlink() for n in ('session-report.json',*videos))
            or scene.name != 'scene.json' or scene.parent.parent.name != 'exports'
            or scene.parent.parent.parent.parent != folder.parent.parent/'scenes'
            or data['schema'] != 'p2-video/1' or data['joints'] != list(JOINTS)
            or data['videos'] != videos or not all((folder/n).is_file() for n in videos)
            or np.shape(data.get('quality')) != (len(data['frames']),2)
            or not np.isfinite(data['quality']).all()
            or data.get('units') != dict(raw='counts',q='real_model_rad',sim_q='model_rad')):
        raise ValueError('Sim / Real 영상 또는 녹화 정보가 손상되었습니다.')
    from real2sim_builder.project import Project
    from .scene_render import SceneView
    from ..scene_preparation import resolve_registered_pose
    project = Project(scene.parents[2], read_only=True)
    _, settings = resolve_registered_pose(project, scene, 'mujoco')
    mapping = data['mapping']
    view = SceneView(scene, 'mujoco', project.root/settings, mapping, explicit=True)
    from .effective_profile import scene_geometry
    if (data['scene'] != view.scene_identity
            or data.get('geometry') != scene_geometry(view.package)
            or plain(view.package.scene['validation'].get('follower_setup')) != data['follower_setup']):
        raise ValueError('녹화한 Scene 또는 Follower와 카메라 구성이 다릅니다.')
    joints = mapping['profile']['joints']
    previous_wrist = None
    render_ids = set()
    for i, row in enumerate(data['frames']):
        raw, q = row.get('raw'), row.get('q')
        if (not isinstance(raw, dict) or raw.keys() != joints.keys()
                or any(type(v) is not int or not 0 <= v < joints[j]['motor']['resolution']
                       for j, v in raw.items())
                or not isinstance(q, list) or len(q) != len(JOINTS)
                or any(type(v) not in (float, int) for v in q)):
            raise ValueError(f'오차 보정 프레임 {i} · 6축 Raw 또는 관절각 기록을 확인하세요.')
        if (row.get('state')!='TELEOP_ACTIVE'
                or type(row.get('render_id')) is not str or row['render_id'] in render_ids
                or not start <= row['camera_ns'] <= row['position_ns'] <= stop
                or not {'camera_start_ns','position_start_ns'} <= row.keys()
                or row.get('frame') != i or 'wrist' not in row
                or row['wrist']['frame'] != i or row['wrist']['camera_ns'] < start):
            raise ValueError('Teleop 녹화 회차 또는 원본 시각이 다릅니다.')
        render_ids.add(row['render_id'])
        wrist = row['wrist']
        if (wrist['position_ns'] != row['position_ns'] or
                not 0 <= wrist['camera_start_ns'] <= wrist['camera_ns'] <= row['position_ns']
                or row['position_ns']-wrist['camera_ns'] > 50_000_000
                or previous_wrist and any(wrist[k]<=previous_wrist[k] for k in ('sequence','camera_ns'))):
            raise ValueError('Wrist 대응 시각 오류')
        previous_wrist = wrist
        expected = [joint_angle(joints[j], raw[j],observation=True) for j in JOINTS]
        if not np.allclose(q, expected, rtol=0, atol=1e-9):
            raise ValueError(f'오차 보정 프레임 {i} · Raw와 Precision 관절각이 일치하지 않습니다.')
        if (type(row.get('pair_id')) is not int or row['pair_id'] < 0
                or i and row['pair_id'] <= data['frames'][i-1]['pair_id']
                or np.shape(row.get('sim_q')) != (6,)
                or not np.allclose(row['sim_q'], q, rtol=0, atol=1e-6)
                or row.get('skew_ms') != (row['position_ns'] - row['camera_ns'])/1e6):
            raise ValueError(f'프레임 {i} · 녹화 쌍 또는 원본 렌더 입력이 변경되었습니다.')
    return data, view


def _samples(rows, *, excluded=None, quality=None, start_ns=None, stop_ns=None):
    q = np.asarray([r['q'] for r in rows], float)
    if q.shape != (len(rows),6) or not np.isfinite(q).all():
        raise ValueError('녹화된 관절 각도를 확인하세요.')
    clocks = ('sequence', 'position_ns', 'camera_ns')
    for i, row in enumerate(rows):
        if (row.get('frame') != i or any(type(row.get(key)) is not int for key in clocks)
                or excluded is None and not 0 <= row['position_ns']-row['camera_ns'] <= 50_000_000
                or any(type(row.get(key, 0)) is not int or not 0 <= row.get(key, 0) <= row[end]
                       for key, end in (('position_start_ns','position_ns'), ('camera_start_ns','camera_ns')))
                or i and any(row[key] <= rows[i-1][key] for key in clocks)):
            raise ValueError(f'오차 보정 프레임 {i} · 영상과 관절값의 시간 순서가 맞지 않습니다.')
    # Freeze the time boundary before inspecting image quality or fit errors.
    first, last = rows[0]['position_ns'], rows[-1]['position_ns']
    if start_ns is not None or stop_ns is not None:
        if (type(start_ns) is not int or type(stop_ns) is not int
                or not 0 <= start_ns <= first < last <= stop_ns):
            raise ValueError('녹화 시작·종료 시각과 관절 측정 시각이 맞지 않습니다.')
        first, last = start_ns, stop_ns
    cut = next((i for i,r in enumerate(rows) if 3*(r['position_ns']-first)>=2*(last-first)),len(rows))
    if cut==0 or cut==len(rows):
        raise ValueError('분석 또는 검증 시간 구간에 자세가 없습니다.')
    rejected = set()
    if excluded is not None:
        for start, end in ((0,cut),(cut,len(rows))):
            threshold = .1*float(np.median([quality[i][0] for i in range(start,end)])) if quality else 0.
            for i in range(start,end):
                row = rows[i]
                if not 0 <= row['position_ns']-row['camera_ns'] <= 50_000_000:
                    reason = '시간 차이 0~50 ms 밖'
                elif quality and quality[i][1] < 5:
                    reason = '노출 부족 또는 가림'
                elif quality and quality[i][0] <= threshold:
                    reason = '선명도 부족'
                else:
                    continue
                excluded.setdefault(reason,[]).append(i)
                rejected.add(i)
    # Exclude returning poses, including poor first appearances. A nearest
    # neighbour index avoids a quadratic scan on operator-timed recordings.
    from scipy.spatial import cKDTree
    # Teleop must pass the same distinct-pose test as the Scene refit.
    tolerance = 1e-3
    nearest, _ = cKDTree(q[:cut,:5]).query(q[cut:,:5], p=np.inf)
    repeated = set(cut + np.flatnonzero(nearest <= tolerance))
    groups = []
    for start, end, count in ((0,cut,6),(cut,len(rows),3)):
        candidates = [i for i in range(start,end) if i not in rejected and i not in repeated]
        while True:
            group = []
            choices = np.asarray(candidates, dtype=int)
            for target in np.linspace(start, end-1, count):
                if not choices.size:
                    break
                pick = int(choices[np.argmin(np.abs(choices-target))])
                group.append(pick)
                choices = choices[np.max(np.abs(q[choices,:5]-q[pick,:5]),axis=1)>tolerance]
            if len(group)==count and np.max(np.ptp(q[group,:5],axis=0))<.08:
                poses = q[candidates,:5]
                axis = int(np.argmax(np.ptp(poses,axis=0)))
                extremes = [candidates[k] for k in (poses[:,axis].argmin(),poses[:,axis].argmax())]
                if np.ptp(q[extremes,axis])>=.08:
                    keep = [i for i in group if all(np.max(np.abs(q[i,:5]-q[j,:5]))>tolerance for j in extremes)]
                    group = extremes + keep[:count-2]
            if len(group)<count or np.max(np.ptp(q[group,:5],axis=0))<.08:
                label = '검증' if start else '분석'
                segment = '마지막' if start else '앞'
                raise ValueError(f'{label} 자세 {len(group)}/{count} · {segment} 구간에서 다른 팔 자세와 0.08 rad 이상 변화 필요')
            if not quality or excluded is None:
                break
            threshold = .1*float(np.median([quality[i][0] for i in group]))
            blurred = [i for i in group if quality[i][0] <= threshold]
            if not blurred:
                break
            excluded.setdefault('선명도 부족',[]).extend(blurred)
            rejected.update(blurred)
            candidates = [i for i in candidates if i not in rejected]
        groups.append(sorted(group))
    return groups


def _image_quality(rgb):
    from scipy.ndimage import laplace
    gray = rgb.mean(axis=2)
    return float(laplace(gray).var()), float(gray.std())


def _decode(path, indices, count, *, quality=None):
    import av
    from ..data.video import frame_seconds, timestamp_tolerance
    requested = sorted(set(indices))
    frames = {}
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        tolerance = timestamp_tolerance(stream)
        if stream.frames and stream.frames != count:
            raise ValueError(f'{path.name} 영상 길이와 측정 프레임 수가 다릅니다.')
        # Finalization checks the whole stream. Review seeks to keyframes and
        # converts only the selected frames to RGB, in chronological order.
        decoder = container.decode(video=0)
        previous = -1
        for i in requested or range(count):
            if i - previous > 250:
                container.seek(int(i / 10 / stream.time_base), stream=stream)
                decoder = container.decode(video=0)
            for frame in decoder:
                at = frame_seconds(frame)
                if requested and at is not None and at < i/10 - tolerance:
                    continue
                if at is None or abs(at-i/10) > tolerance:
                    raise ValueError(f'{path.name} 프레임 {i} · 녹화 시각이 10 FPS 쌍 순서와 일치하지 않습니다.')
                if (frame.width, frame.height) != (640,480):
                    raise ValueError(f'오차 보정 {path.name} 프레임 {i} · 640×480 영상이 필요합니다.')
                if quality is not None:
                    quality[i] = _image_quality(frame.to_ndarray(format='rgb24'))
                if requested:
                    frames[i] = frame.to_ndarray(format='rgb24')
                previous = i
                break
            else:
                raise ValueError(f'{path.name} 프레임 {i}을 읽을 수 없습니다.')
        if not requested and next(decoder,None) is not None:
            raise ValueError('Video frame count differs from measured positions')
    return frames
