"""Read exact CFR episode windows from official MP4 files."""
from .io_primitives import DataError, parse_fps


def video_frames(ep,camera,start,stop):
    """Seek to a keyframe, then require each exact CFR PTS. No previous-frame fallback.

    https://pyav.org/docs/stable/api/container.html#av.container.InputContainer.seek
    """
    import av
    import numpy as np
    from .video import frame_seconds, timestamp_tolerance

    if camera not in ep.media:raise DataError('CURATION_VIDEO_MISSING',camera,'Camera not recorded')
    info=ep.media[camera]
    try:
        fps = float(parse_fps(info.get('fps')))
        offset = float(info.get('from_timestamp', 0.0))
    except (TypeError, ValueError) as error:
        raise DataError('CURATION_INVALID', camera, 'Finite video clock required') from error
    if not np.isfinite(offset):
        raise DataError('CURATION_INVALID', camera, 'Finite video clock required')
    with av.open(str(info['path'])) as container:
        stream=container.streams.video[0];first=offset+start/fps
        # A coarse tick may absorb rounding, but cannot match two frame ordinals.
        tolerance = min(timestamp_tolerance(stream), 0.49 / fps)
        container.seek(int(first/float(stream.time_base)),stream=stream,backward=True)
        index=start
        for frame in container.decode(video=0):
            timestamp = frame_seconds(frame)
            if timestamp is None:raise DataError('CURATION_VIDEO_MISSING',camera,'Decoded frame PTS unavailable')
            expected=offset+index/fps
            if index == start and timestamp < expected - tolerance:
                continue
            if abs(timestamp-expected)>tolerance:raise DataError('CURATION_VIDEO_MISSING',camera,'Selected frame missing or non-CFR timing; no nearest fallback')
            rgb=frame.to_ndarray(format='rgb24')
            if list(rgb.shape)!=list(info['shape']) or rgb.dtype!=np.uint8:raise DataError('CURATION_INVALID',camera,'Decoded RGB shape/dtype differs')
            yield index,timestamp,rgb
            index+=1
            if index>=stop:return
    raise DataError('CURATION_VIDEO_MISSING',camera,'Selected video interval incomplete')
