"""Physical SO-101 alignment preflight. No bus, torque or renderer access."""
from pathlib import Path
import time
import xml.etree.ElementTree as ET

import numpy as np

from scene_contract.effective_calibration import _mapping_identity
from .calibration import JOINTS
from .devices import _file_stamp
from ..data.io_primitives import decode_json, file_sha256


def _numbers(value, shape, name):
    data = np.asarray(value)
    if data.shape != shape or data.dtype.kind not in 'fiu' or not np.isfinite(data).all():
        raise ValueError(f'{name} 형식 또는 단위 확인 필요')
    return data.astype(float)


def _box(value, name):
    box = _numbers(value, (2, 3), name)
    if np.any(box[0] >= box[1]):
        raise ValueError(f'{name} 형상 누락 또는 역전')
    return box


class InstalledPath:
    """Check the quantized sweep against one inspected, guarded installation.

    Collision meshes are reduced to enclosing boxes in link coordinates.
    Adjacent links share a joint and are covered by the installation's measured
    adjacent-joint limits. The tool envelope also encloses the open jaw gap.
    """
    def __init__(self, plan, follower):
        from real2sim_builder.calibration.geometry import compile_link_transforms, mesh_data, origin

        inputs = plan.resolved_inputs
        self.files = {}

        def pin(path, expected):
            stamp = _file_stamp(path)
            if file_sha256(path) != expected:
                raise ValueError(f'{path.name} 지문이 다릅니다')
            self.files[path] = stamp

        entry = inputs['teleop_alignment']
        path = Path(entry['path']).resolve()
        self.configuration = entry.get('configuration')
        self.selection = path, entry['approved_content']
        pin(*self.selection)
        record = decode_json(path.read_bytes())
        if (record['schema'] != 'so101.teleop-alignment/1' or record['joint_order'] != list(JOINTS)
                or record['guarded_empty_workspace'] is not True or record['unloaded_gripper'] is not True
                or not isinstance(record['inspection'], str) or not record['inspection'].strip()):
            raise ValueError('설치·방호·빈 그리퍼 점검 근거 필요')
        self.expires = float(_numbers(record['valid_until_unix_s'], (), 'valid_until_unix_s'))
        self.usb = record['follower_usb_identity']
        if not isinstance(self.usb, dict) or not self.usb.get('serial') or self.usb != getattr(follower, 'usb_identity', None):
            raise ValueError('설치 Follower USB 신원 불일치')
        if record['mapping_identity'] != _mapping_identity(follower.precision_mapper.metadata()):
            raise ValueError('설치 Follower 보정이 달라졌습니다')
        model = Path(inputs['robot_model']['path'])
        pin(model, record['urdf_sha256'])
        if record['urdf_sha256'] != follower.profile['urdf_sha256'] or model.suffix.lower() != '.urdf':
            raise ValueError('설치 모델과 실행 URDF가 다릅니다')
        self.fk = compile_link_transforms(model)
        robot = ET.parse(model).getroot()
        joints = {joint.get('name'): joint for joint in robot.findall('joint') if joint.get('type') != 'fixed'}
        if set(joints) != set(JOINTS):
            raise ValueError('SO-101 6축 관절 모델 확인 필요')
        self.links = [joints[JOINTS[0]].find('parent').get('link')]
        lengths, speeds = [], []
        for name in JOINTS:
            joint = joints[name]
            if joint.get('type') != 'revolute' or joint.find('parent').get('link') != self.links[-1]:
                raise ValueError('직렬 SO-101 관절 체인 확인 필요')
            self.links.append(joint.find('child').get('link'))
            lengths.append(np.linalg.norm(origin(joint.find('origin'))[:3, 3]))
            speeds.append(float(joint.find('limit').get('velocity')))
        self.velocity = _numbers(record['velocity_rad_s'], (6,), 'velocity_rad_s')
        self.acceleration = _numbers(record['acceleration_rad_s2'], (6,), 'acceleration_rad_s2')
        self.tracking = _numbers(record['tracking_error_rad'], (6,), 'tracking_error_rad')
        self.settled_error = _numbers(record['settled_error_rad'], (6,), 'settled_error_rad')
        self.settled_speed = _numbers(record['settled_speed_rad_s'], (6,), 'settled_speed_rad_s')
        self.settle_ns = int(float(_numbers(record['settle_s'], (), 'settle_s'))*1e9)
        self.limits = _numbers(record['adjacent_clearance_rad'], (6, 2),'adjacent_clearance_rad')
        self.quantum = np.abs([follower.profile['joints'][n]['rad_per_count'] for n in JOINTS])
        if (not np.isfinite(speeds).all() or np.any(self.velocity > speeds)
                or np.any(self.velocity < self.quantum*30) or np.any(self.acceleration < self.quantum*30**2)
                or np.any(self.settled_error <= 0) or np.any(self.settled_error > self.tracking)
                or np.any(self.tracking < self.quantum) or np.any(self.tracking > .15) or np.any(self.settled_speed <= 0)
                or np.any(self.settled_speed >= self.velocity) or self.settle_ns <= 0
                or np.any(self.limits[:, 0] >= self.limits[:, 1])):
            raise ValueError('축별 속도·가속도·추종·정착 한계와 30 Hz 정수 분해능 확인 필요')
        self.table = float(_numbers(record['table_z_m'], (), 'table_z_m'))
        self.margin = float(_numbers(record['clearance_m'], (), 'clearance_m'))
        self.obstacles = [_box(value, 'obstacles_m') for value in record['obstacles_m']]
        if self.margin <= 0 or not self.obstacles:
            raise ValueError('테이블·장애물과 여유 거리 실측 필요')
        boxes, owners, radii = [], [], []

        def add(index, box):
            owners.append(index)
            boxes.append(box)
            # The arc length of any point bounds its displacement. The distance
            # from each upstream joint is bounded by the intervening link lengths.
            radius = np.linalg.norm(np.abs(box).max(axis=0))
            radii.append([radius + sum(lengths[j+1:index]) if j < index else 0. for j in range(6)])

        loaded = {}
        for link in robot.findall('link'):
            name = link.get('name')
            if name not in self.links:
                if link.findall('collision') or link.findall('visual'):
                    raise ValueError('추가 링크 충돌 형상 검토 필요')
                continue
            index = self.links.index(name)
            for part in link.findall('collision'):
                mesh = part.find('geometry/mesh')
                if mesh is None:
                    raise ValueError('검증된 SO-101 충돌 메시 필요')
                filename = mesh.get('filename')
                if filename not in loaded:
                    asset = model.parent / filename
                    if asset.suffix.lower() not in ('.stl','.obj'):
                        raise ValueError('검증된 STL 또는 OBJ 충돌 메시 필요')
                    pin(asset, record['mesh_sha256'][filename])
                    loaded[filename] = mesh_data(asset)
                scale = _numbers([float(x) for x in mesh.get('scale','1 1 1').split()], (3,),'mesh scale')
                transform = origin(part.find('origin'))
                points, faces = loaded[filename]
                vertices = (points * scale) @ transform[:3, :3].T + transform[:3, 3]
                if index == 6:
                    # The hooked jaw's single box reaches back into the wrist.
                    # Partition whole triangles so no crossing edge is discarded.
                    triangles = vertices[faces]
                    axis = np.argmax(np.ptp(vertices, axis=0))
                    order = np.argsort(triangles[:, :, axis].mean(axis=1))
                    for group in np.array_split(order, min(len(order), 6)):
                        points = triangles[group].reshape(-1, 3)
                        add(index, _box([points.min(0), points.max(0)], name))
                else:
                    add(index, _box([vertices.min(0), vertices.max(0)], name))
        if set(owners) != set(range(7)) or not np.isfinite(radii).all():
            raise ValueError('기본 링크와 6축 전체 충돌 형상 필요')
        add(5, _box(record['tool_envelope_m'],'tool_envelope_m'))
        self.owners, self.radii = np.array(owners), np.array(radii)
        self.center = np.mean(boxes, axis=1)
        self.half = np.array(boxes)[:, 1] - self.center
        self.checked = None
        self.verify()

    def verify(self):
        if time.time() >= self.expires:
            raise ValueError('설치 점검 기한 만료 · 현장 확인 후 다시 연결하세요.')
        if self.configuration:
            from real2sim_builder.files import read
            config = Path(self.configuration)
            selected = read(config).get('teleop_alignment')
            if not selected or ((config.parent/selected['path']).resolve(),selected['approved_content']) != self.selection:
                raise ValueError('설치 점검 자료가 해제 또는 변경되었습니다. 다시 연결하세요.')
        try:
            if all(_file_stamp(p) == stamp for p, stamp in self.files.items()):
                return
        except OSError:
            pass
        raise ValueError('설치 근거 또는 로봇 형상이 변경되었습니다. 다시 연결하세요.')

    def check(self, start, end):
        self.verify()
        key = tuple(start), tuple(end)
        if key == self.checked:
            return
        # The interpolated path is a straight segment in joint space. For each
        # subinterval enclose *all* poses, rounding and allowed tracking error.
        padding = self.quantum + self.tracking
        if (np.any(np.minimum(start, end)-padding < self.limits[:, 0])
                or np.any(np.maximum(start, end)+padding > self.limits[:, 1])):
            raise ValueError('인접 링크 또는 그리퍼 끼임 검증 범위 밖 · 자세를 조정하세요.')
        count = max(1, int(np.ceil(np.max(abs(end-start))/.02)))
        centers = start + (np.arange(count)[:, None]+.5)/count*(end-start)
        sweep = padding + np.abs(end-start)/(2*count)
        radius = self.radii @ sweep
        poses = [self.fk(dict(zip(JOINTS, q))) for q in centers]
        transforms = np.array([[row[name] for name in self.links] for row in poses])[:, self.owners]
        rotations = transforms[:, :, :3, :3]
        location = np.einsum('nkij,kj->nki', rotations, self.center) + transforms[:, :, :3, 3]
        half = np.einsum('nkij,kj->nki', abs(rotations), self.half) + radius[None, :, None]
        if not np.isfinite(location).all() or not np.isfinite(half).all():
            raise ValueError('유효한 설치 형상과 관절 변환 필요')
        low, high = location-half, location+half
        if np.any(low[:, self.owners>0, 2] <= self.table+self.margin):
            raise ValueError('테이블 충돌 위험 · 경로와 설치 높이를 확인하세요.')
        # Include the empty space between the fingers, even if neither
        # finger individually intersects an obstacle.
        tool = self.owners >= 5
        low[:, -1] = low[:, tool].min(axis=1)
        high[:, -1] = high[:, tool].max(axis=1)
        for lo, hi in self.obstacles:
            if np.any(np.all((low <= hi+self.margin) & (high >= lo-self.margin), axis=2)):
                raise ValueError('장애물 충돌 또는 그리퍼 끼임 위험 · 경로를 비우고 다시 점검하세요.')
        # Common upstream rotations preserve pairwise distance. Test separating
        # planes in both link frames with the remaining relative sweep margin.
        i, j = np.where(self.owners[:, None]+1 < self.owners)
        relative = np.where(np.arange(6) >= self.owners[i, None], self.radii[j], 0.)
        gap = self.margin + relative @ sweep
        delta = location[:, j]-location[:, i]

        def separated(a, b):
            axes = rotations[:, a].swapaxes(2, 3)
            distance = abs(np.einsum('npij,npj->npi', axes, delta))
            projected = abs(axes @ rotations[:, b])
            extent = self.half[a] + np.einsum('npij,pj->npi', projected, self.half[b])
            return np.any(distance > extent + gap[None, :, None], axis=2)

        conflict = np.where(~(separated(i, j) | separated(j, i)))[1]
        if conflict.size:
            a, b = i[conflict[0]], j[conflict[0]]
            raise ValueError(f'로봇 자체 충돌 위험 · {self.links[self.owners[a]]} / '
                             f'{self.links[self.owners[b]]} · 시작 자세를 직접 조정하세요.')
        self.checked = key
