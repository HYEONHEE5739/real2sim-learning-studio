"""Text-preserving edits to user-owned Recipe YAML buffers."""
import json
from pathlib import Path

import yaml


def declared_scene_selection(inputs, base, revisions):
    """Recover the project and revision from either a project path or a saved package."""
    value = inputs.get('scene')
    path = str((Path(base) / value).resolve()) if isinstance(value, str) and value else None
    exact = next((row for row in revisions if path and path in (row['scene'], row.get('previous_scene'))), None)
    project = exact['project'] if exact else path
    revision = inputs.get('scene_revision') or (exact['revision'] if exact else None)
    return path, project, revision


def replace_recipe_scalar(text, section, key, value):
    """Edit the selected YAML scalar while preserving surrounding user comments."""
    data = yaml.safe_load(text)
    root = yaml.compose(text)
    if not isinstance(root, yaml.MappingNode) or not isinstance(data, dict):
        raise ValueError('Recipe는 YAML mapping이어야 합니다')
    nodes = {node.value: item for node, item in root.value}
    if section:
        sub = nodes.get(section)
        nodes = {node.value:item for node,item in sub.value} if isinstance(sub,yaml.MappingNode) else {}
    selected=nodes.get(key)
    if selected is None:
        if section:data.setdefault(section,{})[key]=value
        else:data[key]=value
        candidate=text[:root.start_mark.index]+yaml.safe_dump(data,sort_keys=False,allow_unicode=True)
    else:
        start,end=selected.start_mark.index,selected.end_mark.index
        literal=json.dumps(value,ensure_ascii=False)
        if start==end and start and text[start-1]==':':
            literal=' '+literal
        candidate=text[:start]+literal+text[end:]
    if not isinstance(yaml.safe_load(candidate),dict):
        raise ValueError('Recipe는 YAML mapping이어야 합니다')
    return candidate


def with_objects(text, objects):
    """Replace just the top-level objects mapping, keeping other YAML text intact."""
    root=yaml.compose(text)
    original=yaml.safe_load(text)
    if not isinstance(root,yaml.MappingNode) or not isinstance(original,dict):
        raise ValueError('Recipe는 YAML mapping이어야 합니다.')
    matches=[(key,value) for key,value in root.value if key.value=='objects']
    if len(matches)>1:
        raise ValueError('중복된 objects 항목을 YAML에서 정리하세요.')
    block=yaml.safe_dump({'objects':objects},sort_keys=False,allow_unicode=True)
    if root.flow_style:
        mapping=yaml.safe_dump(objects,default_flow_style=True,width=10**6,allow_unicode=True).strip()
        if matches:
            _,value=matches[0]
            start,end=value.start_mark.index,value.end_mark.index
            updated=text[:start]+mapping+text[end:]
        else:
            end=root.end_mark.index-1
            updated=text[:end]+(', ' if root.value else '')+'objects: '+mapping+text[end:]
    elif not matches:
        end=root.end_mark.index
        prefix=text[:end]
        updated=prefix+('' if prefix.endswith('\n') else '\n')+block+text[end:]
    else:
        key,value=matches[0]
        start=key.start_mark.index
        def last_content(node):
            if isinstance(node,yaml.MappingNode) and node.value:
                return max(last_content(child) for pair in node.value for child in pair) if not node.flow_style else node.end_mark.index
            if isinstance(node,yaml.SequenceNode) and node.value and not node.flow_style:
                return max(map(last_content,node.value))
            return node.end_mark.index
        end=last_content(value)
        if end and text[end-1]!='\n':
            next_line=text.find('\n',end)
            end=len(text) if next_line<0 else next_line+1
        updated=text[:start]+block+text[end:]
    result=yaml.safe_load(updated)
    expected={**original,'objects':objects}
    if result!=expected:
        raise ValueError('objects 블록이 다른 YAML 항목과 별칭으로 연결돼 있습니다.')
    return updated
