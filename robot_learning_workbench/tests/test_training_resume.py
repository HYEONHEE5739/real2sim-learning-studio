from pathlib import Path
import json,yaml
import pytest
from robot_learning_workbench.recipe import read_recipe,prepare_recipe
ROOT=Path(__file__).resolve().parents[2]


def test_closed_official_resume_prepares_new_output_with_explicit_checkpoint(tmp_path):
    from checkpoint_fixture import official_checkpoint
    checkpoint=official_checkpoint(ROOT/'docs/evidence/learning-bundle/runs/act-second/checkpoints/000002')
    cfg=json.loads((checkpoint/'workbench-checkpoint.json').read_text())['config'];cfg.update(resume=True,steps=4,output_dir=str(tmp_path/'new'))
    c=tmp_path/'config.json';c.write_text(json.dumps(cfg));path=tmp_path/'r.yaml';path.write_text(yaml.safe_dump(dict(schema_version=1,stage='train',inputs={'dataset':cfg['dataset']['root'],'training_config':str(c),'checkpoint':str(checkpoint)},execution={'mode':'resume'},output={'directory':str(tmp_path/'new')})))
    plan=prepare_recipe(read_recipe(path))
    from robot_learning_workbench.learning.train import training_command
    argv,config=training_command(plan)
    assert '--resume=true' in argv and '--steps=4' in argv
    assert argv[argv.index('--resume=true')-1].endswith(str(checkpoint/'pretrained_model/train_config.json'))
    assert not (tmp_path/'new').exists()


def test_cross_device_checkpoint_retry(tmp_path,monkeypatch):
    import os,tempfile
    from types import SimpleNamespace
    from robot_learning_workbench.learning import train
    from robot_learning_workbench.data.native import file_sha256
    with tempfile.TemporaryDirectory(dir='/dev/shm') as source:
        root=Path(source)
        assert root.stat().st_dev!=tmp_path.stat().st_dev
        cfg=root/'pretrained_model/train_config.json';cfg.parent.mkdir();cfg.write_text('{}')
        weights=root/'weights';weights.write_bytes(b'measured fixture')
        files={p.relative_to(root).as_posix():file_sha256(p) for p in (cfg,weights)}
        monkeypatch.setattr(train,'checkpoint_record',lambda _:dict(files=files))
        plan=SimpleNamespace(output_path=tmp_path/'train',effective_settings={'execution':{'mode':'resume'}},resolved_inputs={'checkpoint':{'path':root}})
        files['weights']='invalid'
        with pytest.raises(ValueError):train.freeze_inputs(plan,['--config_path=initial'],{})
        assert not (tmp_path/'train.resume-input').exists()
        files['weights']=file_sha256(weights)
        args=train.freeze_inputs(plan,['--config_path=initial'],{})
        assert Path(args[0].split('=',1)[1]).read_text()=='{}'
        assert file_sha256(tmp_path/'train.resume-input/weights')==files['weights']


def test_nonfinite_step_uses_official_abbreviations_and_cadence():
    from robot_learning_workbench.learning.train import nonfinite_step

    assert nonfinite_step('step:2K loss:nan') == 2000
    assert nonfinite_step('step:1.001K loss:nan') == 1001
    assert nonfinite_step('step:1.5K grdn:-Inf') == 1500
    assert nonfinite_step('step:1.25M loss:+inf') == 1_250_000
    assert nonfinite_step('step:1K loss:0.4\nstep:1K loss:nan',log_freq=100,initial_step=900) == 1100


def test_trainer_stops_when_nonfinite_metric_spans_reads(tmp_path,monkeypatch):
    from types import SimpleNamespace
    from robot_learning_workbench import recipe
    from robot_learning_workbench.data.native import DataError
    from robot_learning_workbench.learning import train

    output=tmp_path/'train'
    config={'policy':{'device':'cpu'},'steps':2000,'log_freq':1000}
    saved_config=tmp_path/'config.json'
    saved_config.write_text(json.dumps(config))
    argv=['--config_path='+str(saved_config)]
    dataset=SimpleNamespace(identity=SimpleNamespace(dataset_id='example'))
    monkeypatch.setattr(recipe,'verify_prepared_inputs',lambda _:None)
    monkeypatch.setattr(train,'load_catalog',lambda _:dataset)
    monkeypatch.setattr(train,'training_command',lambda _:(argv,config))
    monkeypatch.setattr(train,'freeze_inputs',lambda *args:argv)
    monkeypatch.setattr(train,'_training_config',lambda *args,**kwargs:config)
    monkeypatch.setattr(train,'_resolved_request',lambda *args,**kwargs:config)
    monkeypatch.setattr(train,'write_experiment_manifest',lambda *args,**kwargs:None)
    sealed=[]

    def seal(folder,**kwargs):
        sealed.append(int(folder.name))
        (folder/'workbench-checkpoint.json').touch()
        return {'step':int(folder.name)}

    monkeypatch.setattr(train,'seal_checkpoint',seal)

    class Trainer:
        pid=0
        code=None
        poll_count=0

        def __init__(self,*args,stdout,**kwargs):
            self.stdout=stdout
            stdout.write(b'step:1K loss:0.65\nstep:2K lo')
            self.checkpoints=output/'checkpoints'
            self.checkpoints.mkdir(parents=True)
            for folder in ('001000','002000'):
                (self.checkpoints/folder).mkdir()
            (self.checkpoints/'last').symlink_to('002000')

        def poll(self):
            self.poll_count+=1
            assert self.poll_count<=4, 'nonfinite metric did not stop the trainer'
            return self.code

        def wait(self):
            return self.code

    stopped=[]

    def stop_child(child):
        stopped.append(True)
        child.code=-15
        return child.code

    def next_chunk(_):
        process.stdout.write(b'ss:nan grdn:0.9\n')

    def launch(*args,**kwargs):
        nonlocal process
        process=Trainer(*args,**kwargs)
        return process

    process=None
    monkeypatch.setattr(train.subprocess,'Popen',launch)
    monkeypatch.setattr(train.time,'sleep',next_chunk)
    monkeypatch.setattr(train,'stop_child',stop_child)
    plan=SimpleNamespace(output_path=output,resolved_inputs={'dataset':{'path':tmp_path}},
        recipe_sha256='d'*64)
    with pytest.raises(DataError) as error:
        train.train(plan,events=lambda _:None,commands=lambda:())
    assert error.value.code=='TRAIN_NONFINITE'
    assert stopped==[True]
    assert sealed==[1000]
