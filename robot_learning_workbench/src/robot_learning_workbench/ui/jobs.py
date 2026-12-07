"""A Qt-owned subprocess for one explicit backend call; no engine in the GUI.

https://doc.qt.io/qt-6.11/qprocess.html
"""
import json
from PyQt6.QtCore import QCoreApplication,QObject,QProcess,QTimer,pyqtSignal,pyqtSlot


_READ_ONLY = {
    'capture_comparisons', 'catalog', 'curation_datasets', 'curation_editor', 'curation_revisions',
    'episode_plot', 'frame', 'hardware_result', 'pipeline_dataset', 'pipeline_scenes',
    'policy_catalog', 'positions', 'precision_profile', 'quality_report', 'refit_captures',
    'device_configurations', 'session_devices', 'session_execution_scenes', 'session_project', 'session_real_setup',
    'source_scenes',
}


class BackendJob(QObject):
    finished=pyqtSignal(object)
    log=pyqtSignal(str)
    def __init__(self,python,parent=None):
        super().__init__(parent);self.python=python;self.process=QProcess(self);self.buffer=bytearray();self.read_only=False
        self.process.readyReadStandardOutput.connect(self.read_stdout)
        self.process.readyReadStandardError.connect(self.read_stderr)
        self.process.finished.connect(self.done)
        self.process.errorOccurred.connect(self.failed)

    @pyqtSlot()
    def read_stdout(self):
        self.buffer.extend(bytes(self.process.readAllStandardOutput()))

    @pyqtSlot()
    def read_stderr(self):
        self.log.emit(bytes(self.process.readAllStandardError()).decode(errors='replace'))
    def failed(self,error):
        message=self.process.errorString();self.log.emit(message)
        if error==QProcess.ProcessError.FailedToStart:self.finished.emit({'ok':False,'error':{'message':message}})
    def start(self,operation,**arguments):
        if self.process.state()!=QProcess.ProcessState.NotRunning:raise RuntimeError('이 작업이 끝난 뒤 다시 실행하세요')
        self.read_only = operation in _READ_ONLY or (
            operation == 'object_library' and arguments.get('action') in ('preview', 'list'))
        from PyQt6.QtCore import QProcessEnvironment
        env=QProcessEnvironment.systemEnvironment()
        if operation=='object_library':
            from real2sim_builder.project import Project
            from real2sim_builder.files import workspace_runtime
            source=workspace_runtime(Project(arguments['project'],read_only=True).root,'physics').get('source')
            if source:
                import os
                from pathlib import Path
                env.insert('PYTHONPATH',str(source)+os.pathsep+env.value('PYTHONPATH'))
                env.insert('LD_LIBRARY_PATH',str(Path(source)/'bin')+os.pathsep+env.value('LD_LIBRARY_PATH'))
        if operation=='hub_resolve':env.insert('HF_HUB_OFFLINE','0')
        self.process.setProcessEnvironment(env)
        self.buffer.clear();self.process.start(self.python,['-B','-m','robot_learning_workbench.ui.operations'])
        self.process.write(json.dumps({'operation':operation,'arguments':arguments}).encode());self.process.closeWriteChannel()
    def done(self,*_):
        self.buffer.extend(bytes(self.process.readAllStandardOutput()))
        try:result=json.loads(self.buffer)
        except ValueError:result={'ok':False,'error':{'message':'Backend 응답을 읽을 수 없습니다 (exit '+str(self.process.exitCode())+'). '+self.buffer.decode(errors='replace')[-2000:]}}
        self.buffer.clear()
        self.finished.emit(result)
    def stop(self):
        if self.process.state()!=QProcess.ProcessState.NotRunning:self.process.terminate()

    def retire(self, cleanup=None):
        """Give disposable read jobs time to exit after their dialog closes."""
        if getattr(self,'retired',False):return
        self.retired=True
        self.finished.disconnect()
        if self.process.state()==QProcess.ProcessState.NotRunning:
            if cleanup is not None:cleanup()
            self.deleteLater()
            return
        self.setParent(QCoreApplication.instance())

        def completed(_):
            if cleanup is not None:cleanup()
            self.deleteLater()

        self.finished.connect(completed)
        timer=QTimer(self)
        timer.setSingleShot(True)
        timer.timeout.connect(self.process.kill)
        timer.start(1000)
        self.stop()
