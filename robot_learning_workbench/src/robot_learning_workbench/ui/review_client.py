"""One Curation decoder process; one in-flight request and one latest target."""
import json,shutil
from pathlib import Path
from PyQt6.QtCore import QObject,QProcess,QTimer,pyqtSignal


class ReviewClient(QObject):
    opened=pyqtSignal(object)
    frame=pyqtSignal(object)
    error=pyqtSignal(str)

    def __init__(self,python,workspace,directory,parent=None):
        super().__init__(parent);self.python=python;self.workspace=str(workspace);self.directory=Path(directory);self.process=QProcess(self);self.closing=False;self.diagnostics=''
        self.process.readyReadStandardOutput.connect(self.read);self.process.started.connect(self.send)
        self.process.errorOccurred.connect(self.failed);self.process.finished.connect(self.ended)
        self.process.readyReadStandardError.connect(self.read_error)
        self.buffer=bytearray();self.latest=None;self.inflight=None;self.number=0;self.epoch=0;self.seek=0;self.context=None
        self.stop_timer=QTimer(self);self.stop_timer.setSingleShot(True);self.stop_timer.timeout.connect(self.stop_process)

    def failed(self,error):
        if error==QProcess.ProcessError.FailedToStart:
            if self.closing:self.ended(-1)
            else:self.error.emit(self.process.errorString())

    def read_error(self):self.diagnostics=(self.diagnostics+bytes(self.process.readAllStandardError()).decode(errors='replace'))[-2000:]

    def ended(self,code,*_):
        self.stop_timer.stop()
        waiting=self.inflight is not None or self.latest is not None
        self.inflight=None
        self.buffer.clear()
        if self.closing:
            shutil.rmtree(self.directory,ignore_errors=True)
            if self.latest is not None:self.start_worker()
        else:
            self.latest=None
            if code or waiting:self.error.emit('Review worker 종료: '+self.diagnostics)

    def select(self,source,selection_id):
        self.epoch+=1;self.context=(source,selection_id)

    def request(self,frame,*,manual=False):
        if self.context is None:return
        if manual:self.seek+=1
        self.number+=1;self.latest=dict(id=self.number,epoch=self.epoch,seek=self.seek,
            source=self.context[0],selection_id=self.context[1],frame=frame)
        if self.closing and self.process.state()!=QProcess.ProcessState.NotRunning:return
        if self.process.state()==QProcess.ProcessState.NotRunning:self.start_worker()
        else:self.send()

    def start_worker(self):
        self.closing=False;self.diagnostics=''
        self.process.start(self.python,['-B','-m','robot_learning_workbench.ui.review_worker','--output',str(self.directory),'--workspace',self.workspace])

    def send(self):
        if self.closing or self.inflight is not None or self.latest is None or self.process.state()!=QProcess.ProcessState.Running:return
        self.inflight=self.latest;self.latest=None;self.process.write(json.dumps(self.inflight).encode()+b'\n')

    def read(self):
        self.buffer.extend(bytes(self.process.readAllStandardOutput()))
        while b'\n'in self.buffer:
            line,_,tail=self.buffer.partition(b'\n');self.buffer=bytearray(tail)
            try:
                response=json.loads(line)
                if not isinstance(response,dict) or type(response.get('id')) is not int:
                    raise ValueError('응답 ID 누락')
            except ValueError:
                self.inflight=None
                if not self.closing:self.error.emit('Review worker 응답 오류')
                self.send()
                continue
            if self.inflight is None or response['id']!=self.inflight['id']:
                continue
            self.inflight=None
            try:
                if self.closing or response['epoch']!=self.epoch:
                    continue
                if response['ok'] and 'info'in response:
                    self.opened.emit(response['info'])
                if not self.closing and response['epoch']==self.epoch and response['seek']==self.seek:
                    if not response['ok']:
                        self.error.emit(response['error'])
                    else:
                        from ..run import read_preview_frame
                        result=response['result'];result['images']={}
                        for camera in result['video_pts_s']:
                            item=read_preview_frame(self.directory,camera)
                            if item is not None and item[0]['frame_index']==result['selection_frame']:result['images'][camera]=item[1]
                        self.frame.emit(result)
            except (OSError, ValueError, KeyError, TypeError) as error:
                self.error.emit('Review worker 응답 오류 · '+str(error))
            finally:
                self.send()

    def close(self):
        self.latest=None;self.epoch+=1
        was_closing=self.closing
        self.closing=True
        if self.process.state()==QProcess.ProcessState.NotRunning:
            self.ended(0)
        elif not was_closing:
            self.process.write(b'{"operation":"close"}\n');self.process.closeWriteChannel()
            self.stop_timer.start(1000)

    def stop_process(self):
        if self.process.state()==QProcess.ProcessState.NotRunning:return
        if self.stop_timer.interval()==1000:
            self.process.terminate()
            self.stop_timer.start(500)
        else:
            self.process.kill()
