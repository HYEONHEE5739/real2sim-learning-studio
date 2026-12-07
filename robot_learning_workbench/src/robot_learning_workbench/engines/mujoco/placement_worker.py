"""Persistent local preview worker. Every reply is one JSON line."""
import base64
from io import BytesIO
import json
import sys

from PIL import Image

from .placement_preview import PlacementPreview, load_revision


def handle(preview, command):
    args = command.get('args', {})
    match command['op']:
        case 'view':
            preview.view = args['name']
        case 'select':
            preview.select(args['name'])
        case 'yaw':
            preview.rotate(**args)
        case 'toggle':
            preview.toggle(**args)
        case 'edit':
            preview.edit(preview.selected,**args)
        case 'pointer':
            preview.pointer(**args)
        case 'zoom':
            # Preserve wheel order across camera distance clamps.
            for delta in args['deltas'] if 'deltas' in args else (args['delta'],):
                preview.zoom(delta)
        case 'settle':
            preview.check_settling()
        case _:
            raise ValueError('Unknown placement preview action')


def main():
    preview=None
    try:
        for line in sys.stdin:
            command={}
            replacement=None
            try:
                command=json.loads(line)
                if command['op']=='open':
                    args=command['args']
                    replacement=PlacementPreview(load_revision(args['path'],args['revision']),args['objects'])
                    current=replacement
                    result=dict(revision=current.package.identity.revision,project=args['project'],
                                surfaces=list(current.surfaces),
                                entries=[dict(id=name,role=spec['role'],editable=name in current.editable)
                                         for name,spec in current.specs.items()])
                    if preview is not None:
                        preview.close()
                        preview = None
                else:
                    if preview is None:
                        raise ValueError('Scene Revision부터 여세요.')
                    handle(preview,command)
                    current=preview
                    result={}
                rgb=current.draw()
                buffer=BytesIO()
                Image.fromarray(rgb).save(buffer,format='PNG',compress_level=1)
                result.update(ok=True, state=current.state(), image=base64.b64encode(buffer.getvalue()).decode('ascii'))
                if replacement is not None:
                    preview=replacement
            except (ValueError, KeyError, IndexError, TypeError, OSError, RuntimeError) as error:
                result=dict(ok=False,message=str(error),state=preview.state() if preview and command.get('op')!='open' else None)
            finally:
                if replacement is not None and replacement is not preview:
                    replacement.close()
            print(json.dumps(result,allow_nan=False),flush=True)
    finally:
        if preview is not None:
            preview.close()


if __name__=='__main__':
    main()
