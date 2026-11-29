from real2sim_builder.project import Project,Candidate
from real2sim_builder.files import sha


def test_blender_selective_authoring_creates_real_usda_and_separate_collision(tmp_path,monkeypatch):
    from real2sim_builder.rendering import author_object_assets
    from real2sim_builder.object_assets import inspect_usda
    from pathlib import Path
    import os
    blender=Path(os.environ.get('REAL2SIM_BLENDER','/home/hyeonhee/apps/blender/blender'))
    assert blender.is_file(),'Use installed Blender; never download a test runtime'
    monkeypatch.setenv('REAL2SIM_BLENDER',str(blender))
    p=Project.create(tmp_path/'projects','blender');c=Candidate.create(p,'model')
    script=tmp_path/'author.py';script.write_text('''import bpy
bpy.ops.mesh.primitive_cube_add(size=.03)
obj=bpy.context.object;obj.name="block";obj["r2s_id"]="block"
mat=bpy.data.materials.new("red");mat.use_nodes=True
mat.node_tree.nodes.get("Principled BSDF").inputs["Base Color"].default_value=(.8,.1,.1,1)
obj.data.materials.append(mat)
bpy.ops.mesh.primitive_cube_add(size=.03)
col=bpy.context.object;col.name="collision";col["r2s_collision"]=True;col.parent=obj;col.hide_render=True
''')
    original=sha(c.root/'candidate_scene.yaml')
    result=author_object_assets(c,script,['block'])
    assert result['status']=='REGISTERED_UNVALIDATED'
    assert not list((p.root/'input/object_assets').glob('*/v*/manifest.json'))
    record=result['assets'][0]
    assert record['manifest'].startswith('../../object_assets/')
    entry=p.root/record['manifest'];entry=entry.parent/record['entry']
    inspect_usda(entry)
    assert record['collision_status']=='AUTHORED_UNVALIDATED' and len(record['visual'])==1 and len(record['collision'])==1
    assert sha(c.root/'candidate_scene.yaml')==original
    assert record['source_blend']=='source.blend'
    assert set(result['previews']['block'])=={'front','side','top','isometric'}
    from PIL import Image
    for path in result['previews']['block'].values():
        with Image.open(path)as image:assert image.size==(320,320)


def test_object_authoring_cannot_write_other_project_files(tmp_path,monkeypatch):
    from real2sim_builder.rendering import author_object_assets
    from pathlib import Path
    import os,subprocess,pytest
    monkeypatch.setenv('REAL2SIM_BLENDER',os.environ['REAL2SIM_BLENDER'])
    p=Project.create(tmp_path/'projects','protected');c=Candidate.create(p,'only_new')
    protected=p.root/'input/protected.txt';protected.write_text('original')
    script=tmp_path/'bad.py';script.write_text('from pathlib import Path\nPath('+repr(str(protected))+').write_text("overwritten")\n')
    with pytest.raises(subprocess.CalledProcessError):author_object_assets(c,script,['new_object'])
    assert protected.read_text()=='original'and c.info['status']=='OPEN'
    assert not list((p.workspace/'object_assets').glob('*/*/manifest.json'))


def open_cup_script():
    return '''import bpy,math
from mathutils import Matrix
root=bpy.data.objects.new("cup",None);bpy.context.scene.collection.objects.link(root);root["r2s_id"]="cup"
vertices=[];faces=[];count=48
# Four rings: outer bottom/top, inner bottom/top. Known synthetic dimensions.
for radius,z in [(.04,-.05),(.04,.05),(.037,-.047),(.037,.05)]:
    vertices += [(radius*math.cos(2*math.pi*i/count),radius*math.sin(2*math.pi*i/count),z) for i in range(count)]
for i in range(count):
    j=(i+1)%count
    faces += [(i,j,count+j,count+i),(2*count+i,3*count+i,3*count+j,2*count+j),
              (count+i,count+j,3*count+j,3*count+i)]
faces += [tuple(reversed(range(count))),tuple(range(2*count,3*count))]
mesh=bpy.data.meshes.new("cup_visual");mesh.from_pydata(vertices,[],faces);mesh.update()
visual=bpy.data.objects.new("Visual",mesh);bpy.context.scene.collection.objects.link(visual);visual.parent=root
mat=bpy.data.materials.new("white");mat.use_nodes=True;visual.data.materials.append(mat)
bpy.ops.mesh.primitive_cylinder_add(vertices=48,radius=.04,depth=.003,location=(0,0,-.0485))
bottom=bpy.context.object;bottom.name="CollisionBottom";bottom.parent=root;bottom["r2s_collision"]=True
for i in range(16):
    angle=i*2*math.pi/16
    bpy.ops.mesh.primitive_cube_add(size=1,location=(.0385*math.cos(angle),.0385*math.sin(angle),0))
    obj=bpy.context.object;obj.name="CollisionWall";obj.parent=root;obj["r2s_collision"]=True
    obj.data.transform(Matrix.Diagonal((.003,2*.0385*math.tan(math.pi/16)*1.03,.1,1)))
    obj.rotation_euler.z=angle
'''


def test_open_cup_keeps_visual_and_convex_collision_separate_and_block_reaches_bottom(tmp_path,monkeypatch):
    from real2sim_builder.rendering import author_object_assets
    from real2sim_builder.object_assets import instance_operation
    from real2sim_builder.scene import value
    from real2sim_builder.exporters import mjcf
    from test_builder_export import legacy_scene
    import numpy as np,os,mujoco
    monkeypatch.setenv('REAL2SIM_BLENDER',os.environ['REAL2SIM_BLENDER'])
    p=Project.create(tmp_path/'projects','open cup');p.save_scene(legacy_scene());c=Candidate.create(p,'cup_drop')
    script=tmp_path/'cup.py';script.write_text(open_cup_script())
    record=author_object_assets(c,script,['cup'])['assets'][0]
    assert len(record['visual'])==1 and len(record['collision'])==17
    pose=np.eye(4);pose[:3,3]=[.2,0,.05]
    c.edit([instance_operation(p,record['manifest'],'cup',pose=pose.tolist(),role='receptacle')])
    c.edit([{'op':'add_object','id':'drop','dimensions':[.02]*3,'pose':np.array([[1,0,0,.2],[0,1,0,0],[0,0,1,.16],[0,0,0,1]]).tolist(),
        'role':'manipulable_object','visual':{'type':'box'},'collision':{'type':'box'}}])
    scene=c.scene;scene['objects'][-1]['physics']={'mass_kg':value(.03,'estimated'),'friction':value(.5,'estimated')}
    path=tmp_path/'cup.xml';mjcf.export(scene,p.root,path);model=mujoco.MjModel.from_xml_path(str(path));data=mujoco.MjData(model)
    for _ in range(600):mujoco.mj_step(model,data)
    body=mujoco.mj_name2id(model,mujoco.mjtObj.mjOBJ_BODY,'drop')
    assert .01<data.xpos[body,2]<.02,'Cup interior was blocked or the block fell through the floor'


def test_blender_child_timeout_and_stop_reap_only_owned_process(tmp_path,monkeypatch):
    from real2sim_builder import rendering
    import sys,os,pytest
    executable=tmp_path/'blender_boundary'
    executable.write_text('#!'+sys.executable+'\n'+'''import os,sys,time
from pathlib import Path
folder=Path(sys.argv[-1]).parent
(folder/'pid').write_text(str(os.getpid()))
time.sleep(20)
''');executable.chmod(0o700)
    monkeypatch.setattr(rendering,'capability',lambda:{'available':True,'executable':str(executable)})
    for mode in ['timeout','stop']:
        folder=tmp_path/mode
        def checkpoint():
            if (folder/'pid').exists():raise InterruptedError('stop requested')
        expected=TimeoutError if mode=='timeout'else InterruptedError
        with pytest.raises(expected):rendering.invoke({},folder,timeout_s=.4,checkpoint=checkpoint if mode=='stop'else None)
        pid=int((folder/'pid').read_text())
        with pytest.raises(ProcessLookupError):os.kill(pid,0)


def test_object_sandbox_hides_unrelated_files_credentials_and_host_network(tmp_path,monkeypatch):
    from real2sim_builder.rendering import author_object_assets
    import os,socket
    monkeypatch.setenv('REAL2SIM_BLENDER',os.environ['REAL2SIM_BLENDER'])
    monkeypatch.setenv('FAKE_AUTH_ACCESS_TOKEN','never-forward-this-test-value')
    private=tmp_path/'fake-private';private.mkdir();(private/'auth.json').write_text('fake secret')
    listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen();port=listener.getsockname()[1]
    p=Project.create(tmp_path/'projects','sandbox allowlist');c=Candidate.create(p,'isolated')
    script=tmp_path/'author.py';script.write_text('''import bpy,os,socket
from pathlib import Path
assert not Path('''+repr(str(private/'auth.json'))+''').exists(), 'unrelated host file readable'
assert 'FAKE_AUTH_ACCESS_TOKEN'not in os.environ, 'credential environment leaked'
assert os.environ['HOME']=='/nonexistent'
connection=socket.socket();connection.settimeout(.3)
assert connection.connect_ex(('127.0.0.1','''+str(port)+'''))!=0, 'host network reachable'
connection.close()
bpy.ops.mesh.primitive_cube_add(size=.03)
obj=bpy.context.object;obj['r2s_id']='block'
bpy.ops.mesh.primitive_cube_add(size=.03)
col=bpy.context.object;col.parent=obj;col['r2s_collision']=True;col.hide_render=True
''')
    try:
        result=author_object_assets(c,script,['block'])
        assert result['assets'][0]['collision']and result['assets'][0]['visual']
    finally:listener.close()


def test_captured_robot_is_not_reinitialized_as_an_image_object():
    from real2sim_builder.authoring import geometry_specs
    scene={'objects':[],'robot_model':{'path':'captured.urdf'}}
    config={'objects':{'robot':{'role':'reference_robot','geometry':{'kind':'box','dimensions_m':[.2,.2,.2],'provenance':'estimated','evidence':['image']}}}}
    assert geometry_specs(config,scene)==[]


def test_saved_measurement_semantics_survive_asset_attachment():
    from real2sim_builder.authoring import geometry_specs
    from real2sim_builder.scene import value
    config={'objects':{'cup':{'role':'receptacle'}},'measurements':[{'id':'cup','kind':'container','dimensions_m':[.07,.07,.065],'evidence':['caliper']}]}
    before=geometry_specs(config,{'objects':[]})
    scene={'objects':[{'id':'cup','role':'receptacle','dimensions':value([.07,.07,.065],'measured',['caliper']),'collision':{'type':'compound'}}]}
    assert geometry_specs(config,scene)==before
