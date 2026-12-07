"""Record and inspect Workbench episode topics with system ROS 2 Python."""
import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack
from hashlib import sha256
import json
import math
from pathlib import Path
import sys
import tempfile
import time

from builtin_interfaces.msg import Time
from geometry_msgs.msg import TransformStamped
from rclpy.serialization import deserialize_message, serialize_message
import rosbag2_py
from sensor_msgs.msg import CameraInfo, Image, JointState
from std_msgs.msg import Header, String
from tf2_msgs.msg import TFMessage

if __package__:
    from .contract import CAMERAS, JOINTS, NANOSECONDS, new_output, timing_report, transform_digest, validate_header
else:
    from contract import CAMERAS, JOINTS, NANOSECONDS, new_output, timing_report, transform_digest, validate_header

IMAGE_TOPICS = {f'/{name}/image': name for name in CAMERAS}
INFO_TOPICS = {f'/{name}/camera_info': name for name in CAMERAS}
TOPICS = {'/joint_states': JointState, '/tf': TFMessage, '/tf_static': TFMessage, '/robot_description': String,
          **dict.fromkeys(IMAGE_TOPICS, Image), **dict.fromkeys(INFO_TOPICS, CameraInfo)}
STATIC_TOPICS = ('/tf_static', '/robot_description')
IDENTITY_R = [1., 0., 0., 0., 1., 0., 0., 0., 1.]


def qos(topic):
    """ROS Humble rosbag2 stores the offered DDS profile as YAML."""
    sensor = topic in IMAGE_TOPICS
    retained = topic in STATIC_TOPICS
    return dict(history=1, depth=5 if sensor else 1 if retained else 100,
                reliability=2 if sensor else 1, durability=1 if retained else 2,
                deadline={'sec': 0, 'nsec': 0}, lifespan={'sec': 0, 'nsec': 0},
                liveliness=1, liveliness_lease_duration={'sec': 0, 'nsec': 0},
                avoid_ros_namespace_conventions=False)


def bag_storage(folder):
    return rosbag2_py.StorageOptions(uri=str(folder), storage_id='sqlite3')


def ros_header(ns, frame_id):
    sec, nanosec = divmod(ns, NANOSECONDS)
    return Header(stamp=Time(sec=sec, nanosec=nanosec), frame_id=frame_id)


def tf_message(edges, stamp):
    transforms = []
    for edge in edges:
        transform = TransformStamped(header=ros_header(stamp, edge['parent']), child_frame_id=edge['child'])
        translation = transform.transform.translation
        translation.x, translation.y, translation.z = edge['xyz_m']
        rotation = transform.transform.rotation
        rotation.x, rotation.y, rotation.z, rotation.w = edge['quat_xyzw']
        transforms.append(transform)
    return TFMessage(transforms=transforms)


def camera_messages(camera, stamp, data):
    header = ros_header(stamp, camera['frame_id'])
    width, height = camera['width'], camera['height']
    if len(data) != width * height * 3 or camera['encoding'] != 'rgb8':
        raise ValueError('RGB byte count/encoding differs from the camera grid')
    return (Image(header=header, width=width, height=height, encoding=camera['encoding'], step=width*3, data=data),
            CameraInfo(header=header, width=width, height=height, distortion_model=camera['distortion_model'],
                       k=camera['k'], d=camera['d'], r=IDENTITY_R, p=camera['p']))


def _write(folder, bundle, index):
    writer = rosbag2_py.SequentialWriter()
    writer.open(bag_storage(folder), rosbag2_py.ConverterOptions('cdr', 'cdr'))
    try:
        for topic, cls in TOPICS.items():
            package = cls.__module__.split('.')[0]
            writer.create_topic(rosbag2_py.TopicMetadata(name=topic, type=f'{package}/msg/{cls.__name__}',
                                                         serialization_format='cdr',
                                                         offered_qos_profiles=json.dumps([qos(topic)])))
        def publish(topic, message, stamp):
            writer.write(topic, serialize_message(message), stamp)

        first = index['rows'][0]['joint_ns']
        description = (bundle/'robot.urdf').read_bytes()
        if sha256(description).hexdigest() != index['robot_description_sha256']:
            raise ValueError('Robot description differs from the published index')
        publish('/robot_description', String(data=description.decode('utf-8')), first)
        publish('/tf_static', tf_message(index['static_tf'], first), first)
        with (bundle/'frames.jsonl').open(encoding='utf-8') as lines:
            for number, (line, row) in enumerate(zip(lines, index['rows'], strict=True)):
                frame = json.loads(line)
                if frame['index'] != number or transform_digest(frame['tf']) != row['dynamic_tf_sha256']:
                    raise ValueError('Frame order or dynamic TF differs from the published index')
                ns = row['joint_ns']
                joint = JointState(header=ros_header(ns, 'robot_base'), name=list(JOINTS), position=row['q_rad'])
                publish('/joint_states', joint, ns)
                publish('/tf', tf_message(frame['tf'], ns), ns)
                for name in CAMERAS:
                    data = (bundle/name/f'{number:08}.rgb').read_bytes()
                    if sha256(data).hexdigest() != row['image_sha256'][name]:
                        raise ValueError(f'Frame {number} {name} RGB integrity mismatch')
                    camera_ns = row['camera_ns'][name]
                    image, info = camera_messages(index['cameras'][name],
                                                  ns if camera_ns is None else camera_ns, data)
                    publish(f'/{name}/image', image, ns)
                    publish(f'/{name}/camera_info', info, ns)
    finally:
        # Humble finalizes sqlite and metadata.yaml in the writer destructor.
        del writer


def read_index(path):
    index = json.loads(path.read_text(encoding='utf-8'))
    validate_header(index)
    return index


def record(bundle, output):
    bundle = Path(bundle).resolve()
    output = new_output(output, bundle)
    index = read_index(bundle/'episode.json')
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.ros2-bag-', dir=output.parent) as temp:
        stage = Path(temp)/'bag'
        _write(stage, bundle, index)
        (stage/'bridge_index.json').write_text(json.dumps(index, allow_nan=False)+'\n', encoding='utf-8')
        if not (stage/'metadata.yaml').is_file():
            raise ValueError('rosbag2 writer did not finalize')
        # sqlite metadata names use relative paths.
        stage.rename(new_output(output))


def stamp(header):
    return header.stamp.sec * NANOSECONDS + header.stamp.nanosec


def _valid_transform(msg):
    pos, quat = msg.transform.translation, msg.transform.rotation
    return (all(map(math.isfinite, (pos.x, pos.y, pos.z, quat.x, quat.y, quat.z, quat.w)))
            and math.isclose(math.hypot(quat.x, quat.y, quat.z, quat.w), 1., abs_tol=1e-6))


def _transform_data(msg):
    pos, quat = msg.transform.translation, msg.transform.rotation
    return dict(parent=msg.header.frame_id, child=msg.child_frame_id,
                xyz_m=[pos.x, pos.y, pos.z], quat_xyzw=[quat.x, quat.y, quat.z, quat.w])


def inspect_bag(folder, *, tolerance_ms=20.):
    """Check the serialized robot, topic counts, frame alignment and source clocks."""
    if not math.isfinite(tolerance_ms) or tolerance_ms < 0:
        raise ValueError('Clock skew tolerance must be finite and nonnegative')
    index = read_index(folder/'bridge_index.json')
    rows = index['rows']
    by_stamp = {row['joint_ns']: i for i, row in enumerate(rows)}
    samples = defaultdict(list)
    counts = Counter()
    issues = Counter()
    tf_rows = set()
    dynamic_edges = {tuple(edge) for edge in index['dynamic_edges']}
    static_edges = {(edge['parent'], edge['child']) for edge in index['static_tf']}
    static_values = index['static_tf']
    graph = static_edges | dynamic_edges
    by_child = {child: parent for parent, child in graph}
    expected_frames = {'robot_base', 'eef', *(camera['frame_id'] for camera in index['cameras'].values())}
    for frame in expected_frames | by_child.keys():
        seen = set()
        cursor = frame
        while cursor != 'world' and cursor in by_child and cursor not in seen:
            seen.add(cursor)
            cursor = by_child[cursor]
        if cursor != 'world':
            issues['tf_graph'] += 1
    if len(by_child) != len(graph) or by_child.get('robot_base') != 'world' or by_child.get('eef') != 'robot_base':
        issues['tf_graph'] += 1

    reader = rosbag2_py.SequentialReader()
    reader.open(bag_storage(folder), rosbag2_py.ConverterOptions('cdr', 'cdr'))
    previous = None
    while reader.has_next():
        topic, data, bag_time = reader.read_next()
        counts[topic] += 1
        if previous is not None and bag_time < previous:
            issues['backward_bag_times'] += 1
        previous = bag_time
        if topic not in TOPICS:
            issues['unexpected_topics'] += 1
            continue
        message = deserialize_message(data, TOPICS[topic])
        row_id = by_stamp.get(bag_time)
        if topic == '/robot_description':
            if sha256(message.data.encode('utf-8')).hexdigest() != index['robot_description_sha256']:
                issues['robot_description'] += 1
        elif topic in ('/tf', '/tf_static'):
            edges = [(m.header.frame_id, m.child_frame_id) for m in message.transforms]
            static = topic == '/tf_static'
            if (len(set(edges)) != len(edges) or set(edges) != (static_edges if static else dynamic_edges)
                    or any(not _valid_transform(m) or stamp(m.header) != bag_time for m in message.transforms)):
                issues['tf_frames_or_stamp'] += 1
            if static and message != tf_message(static_values, bag_time):
                issues['static_tf_value'] += 1
            if not static:
                tf_rows.add(row_id)
                if row_id is None or transform_digest([_transform_data(m) for m in message.transforms]) != rows[row_id]['dynamic_tf_sha256']:
                    issues['dynamic_tf_values'] += 1
        else:
            samples[topic].append((row_id, stamp(message.header)))
            if row_id is None:
                continue
            row = rows[row_id]
            if topic == '/joint_states':
                if (tuple(message.name) != JOINTS or list(message.position) != row['q_rad']
                        or message.header.frame_id != 'robot_base'):
                    issues['joint_state_values'] += 1
                continue
            name = (IMAGE_TOPICS if topic in IMAGE_TOPICS else INFO_TOPICS)[topic]
            camera = index['cameras'][name]
            if (message.header.frame_id != camera['frame_id'] or message.width != camera['width']
                    or message.height != camera['height']):
                issues['camera_frame_or_resolution'] += 1
            if topic in IMAGE_TOPICS:
                if (message.encoding != camera['encoding'] or message.step != camera['width']*3
                        or sha256(message.data).hexdigest() != row['image_sha256'][name]):
                    issues['rgb_bytes_or_encoding'] += 1
            elif (list(message.k) != camera['k'] or list(message.d) != camera['d']
                  or list(message.p) != camera['p'] or list(message.r) != IDENTITY_R
                  or message.distortion_model != camera['distortion_model']):
                issues['camera_info_values'] += 1

    sample_reports = {}
    for topic in ('/joint_states', *IMAGE_TOPICS, *INFO_TOPICS):
        name = 'joint' if topic == '/joint_states' else topic.split('/')[1]
        sample_reports[topic] = timing_report(rows, name, samples[topic], tolerance_ns=round(tolerance_ms*1e6))
    for name in CAMERAS:
        if samples[f'/{name}/image'] != samples[f'/{name}/camera_info']:
            issues['image_info_alignment'] += 1
    expected_counts = {topic: 1 if topic in STATIC_TOPICS else len(rows) for topic in TOPICS}
    if counts != expected_counts or tf_rows != set(range(len(rows))):
        issues['topic_counts_or_tf_coverage'] += 1
    if any(report[key] for report in sample_reports.values() for key in
           ('missing_frames', 'duplicate_rows', 'unexpected_rows', 'nonincreasing_stamps', 'stamp_mismatches',
            'out_of_tolerance')):
        issues['stream_timing'] += 1
    return {'ok': not issues, 'clock': index['clock'], 'source': index['source'],
            'recorded_eef_max_delta_m': index['recorded_eef_max_delta_m'],
            'recorded_eef_max_angle_rad': index['recorded_eef_max_angle_rad'],
            'tolerance_ms': tolerance_ms, 'topic_counts': dict(counts),
            'timing': sample_reports, 'issues': dict(issues)}


def probe_replay(folder, timeout, *, reliable_images=False):
    """Subscribe to the replayed DDS topics and verify their delivered counts and TF chain."""
    from rclpy import create_node, init, shutdown, spin_once
    from rclpy.qos import QoSProfile, ReliabilityPolicy, DurabilityPolicy
    from rosgraph_msgs.msg import Clock
    from tf2_ros import Buffer

    index = read_index(folder/'bridge_index.json')
    count = len(index['rows'])
    target = {topic: 1 if topic in STATIC_TOPICS else count for topic in TOPICS}
    observed = Counter()
    init()
    with ExitStack() as resources:
        resources.callback(shutdown)
        node = create_node('workbench_bag_probe')
        resources.callback(node.destroy_node)
        buffer = Buffer()
        latest_tf_stamp = None
        first_quiet = None
        empty_tf = False

        def consume(topic, msg):
            nonlocal latest_tf_stamp, empty_tf
            observed[topic] += 1
            if topic in ('/tf', '/tf_static'):
                if not msg.transforms:
                    empty_tf = True
                    return
                apply = buffer.set_transform_static if topic == '/tf_static' else buffer.set_transform
                for transform in msg.transforms:
                    apply(transform, 'workbench_bag')
                if topic == '/tf':
                    latest_tf_stamp = msg.transforms[0].header.stamp

        for topic, cls in {**TOPICS, '/clock': Clock}.items():
            best_effort = topic == '/clock' or topic in IMAGE_TOPICS and not reliable_images
            profile = QoSProfile(depth=128, reliability=ReliabilityPolicy.BEST_EFFORT if
                                 best_effort else ReliabilityPolicy.RELIABLE,
                                 durability=DurabilityPolicy.TRANSIENT_LOCAL if topic in STATIC_TOPICS
                                 else DurabilityPolicy.VOLATILE)
            node.create_subscription(cls, topic, lambda msg, name=topic: consume(name, msg), profile)
        print('Replay probe ready', file=sys.stderr, flush=True)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            spin_once(node, timeout_sec=.05)
            if all(observed[key] >= expected for key, expected in target.items()) and observed['/clock']:
                first_quiet = first_quiet or time.monotonic()
                if time.monotonic() - first_quiet >= .2:
                    break
        from rclpy.time import Time as RosTime

        at = RosTime.from_msg(latest_tf_stamp) if latest_tf_stamp is not None else RosTime()
        frames = ['robot_base', 'eef', *(info['frame_id'] for info in index['cameras'].values())]
        resolved = {frame: bool(buffer.can_transform('world', frame, at)) for frame in frames}
        return {'ok': not empty_tf and all(observed[key] == n for key, n in target.items())
                and bool(observed['/clock']) and all(resolved.values()),
                'topic_counts': dict(observed), 'world_tf_resolved': resolved}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    write = commands.add_parser('record')
    write.add_argument('bundle', type=Path)
    write.add_argument('bag', type=Path)
    verify = commands.add_parser('verify')
    verify.add_argument('bag', type=Path)
    verify.add_argument('--tolerance-ms', type=float, default=20.)
    probe = commands.add_parser('probe-replay')
    probe.add_argument('bag', type=Path)
    probe.add_argument('--timeout', type=float, default=20.)
    probe.add_argument('--reliable-images', action='store_true')
    args = parser.parse_args()
    if args.command == 'record':
        record(args.bundle, args.bag)
        return 0
    result = (inspect_bag(args.bag, tolerance_ms=args.tolerance_ms) if args.command == 'verify'
              else probe_replay(args.bag, args.timeout, reliable_images=args.reliable_images))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
