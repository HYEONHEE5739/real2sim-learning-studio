"""One recorded-observation list, shared by Capture and read-only Real/Sim."""
import time
from pathlib import Path
from PyQt6.QtCore import QSignalBlocker,QSize,Qt,pyqtSignal
from PyQt6.QtGui import QImageReader,QPixmap
from PyQt6.QtWidgets import QTableWidget,QTableWidgetItem,QHeaderView
from .session_results import ResultsDialog


def thumbnail(path, width, height):
    reader = QImageReader(str(path))
    size = reader.size()
    if not size.isValid():
        return QPixmap()
    size.scale(QSize(width, height), Qt.AspectRatioMode.KeepAspectRatio)
    reader.setScaledSize(size)
    return QPixmap.fromImage(reader.read())


def capture_eligibility_text(row):
    if row.get('kind')=='scene_materials':
        return '부적격 (사유: 측정 관절값 미연결)'
    if row.get('eligible_for_calibration') is True:
        return '적격'
    if row.get('eligible_for_calibration') is not False:
        return ''
    reasons=[]
    for reason in row.get('quality', []):
        camera=reason.partition(':')[0].title()
        if reason.startswith('Moving or warming-up'):
            stability=row.get('stability',{})
            span=stability.get('arm_span_deg',0.)
            limit=stability.get('thresholds',{}).get('arm_span_deg',1.)
            reasons.append(f'팔 움직임 {span:.2f}° > {limit:.2f}°' if span>limit else '자세 안정성 미충족')
        elif 'stable measured coverage unavailable' in reason:
            reasons.append(f'{camera} 안정 시간 구간 미충족')
        elif 'blurred or textureless' in reason:
            continue
        else:
            reasons.append(reason)
    return '부적격 (사유: '+(', '.join(reasons) or '캡처 품질 기준 미충족')+')'


class SnapshotTable(QTableWidget):
    error=pyqtSignal(str)
    def __init__(self,*,paired=False,parent=None,python=None):
        headers=['#','시간','Real Side','Sim Side','Real Wrist','Sim Wrist','관절 상태 (rad)','상태']if paired else['#','시간','Side','Wrist','관절 상태 (rad)','상태']
        super().__init__(0,len(headers),parent);self.rows=[];self.q_column=6 if paired else 4
        self.python=python
        self.cameras={2:'side',3:'sim_side',4:'wrist',5:'sim_wrist'}if paired else{2:'side',3:'wrist'}
        self.setHorizontalHeaderLabels(headers);self.setMinimumHeight(110);self.setMaximumHeight(180);self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        for c in range(len(headers)):self.setColumnWidth(c,75 if c in self.cameras else 90)
        if not paired:self.setColumnWidth(self.q_column+1,215)
        self.setColumnWidth(0,35);self.horizontalHeader().setSectionResizeMode(self.q_column,QHeaderView.ResizeMode.Stretch);self.cellDoubleClicked.connect(self.details)
        # The thumbnail scales to its cell, so its source pixels must not size the row.
        rows=self.verticalHeader()
        rows.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        rows.setDefaultSectionSize(60)
        rows.hide()  # The first column already displays the row number.
        self.setIconSize(QSize(72, 56))
        self.setWordWrap(False)
    def reset(self):self.rows=[];self.setRowCount(0)
    def reject(self,command_id,reason):
        if not command_id:return
        row=next((r for r in self.rows if r.get('command_id')==command_id),None)
        if row is not None:self.append({**row,'phase':'FAILED','error':reason})
    def discard_failed_attempts(self, ids):
        indexes=[i for i,row in enumerate(self.rows)
                 if row['id'] in ids and row.get('phase')=='FAILED' and not row.get('path')]
        with QSignalBlocker(self):
            for index in reversed(indexes):
                self.rows.pop(index)
                self.removeRow(index)
            for index in range(indexes[0] if indexes else self.rowCount(),self.rowCount()):
                self.item(index,0).setText(str(index+1))
        return len(indexes)
    def finish_pending(self,reason):
        for row in list(self.rows):
            if row.get('phase')not in(None,'REGISTERED','FAILED')and row.get('status')!='SAVED':self.append({**row,'phase':'FAILED','error':reason})
    def append(self,row):
        i=next((i for i,r in enumerate(self.rows)
                if row.get('id') and r.get('id')==row['id']
                and (not row.get('path') or not r.get('path') or r['path']==row['path']
                     or row.get('command_id') and r.get('command_id')==row['command_id'])),None)
        previous=self.rows[i]if i is not None else{}
        row={**previous,**row}
        if i is None:i=self.rowCount();self.rows.append(row);self.insertRow(i)
        else:self.rows[i]=row
        stamp=time.strftime('%H:%M:%S',time.localtime(row['unix_ns']/1e9))if row.get('unix_ns')else'시각 미기록'
        labels={'REQUESTED':'촬영 요청','OBSERVED':'관측 확보','QUEUED':'저장 대기','RAW_SAVED':'원본 저장','SIM_PAIR':'Sim/Pair 처리','REGISTERING':'등록 중','FAILED':'실패'}
        phase=row.get('phase');status=labels.get(phase,'Pair 저장'if row.get('paired')else'Capture 저장')
        if not row.get('paired') and phase in (None,'RAW_SAVED','REGISTERING','REGISTERED'):
            status=capture_eligibility_text(row) or status
        for c,value in{0:i+1,1:stamp,self.q_column:', '.join(f'{q:.4f}'for q in row.get('q_measured',[])),self.q_column+1:status}.items():self.setItem(i,c,QTableWidgetItem(str(value)))
        self.item(i,self.q_column+1).setToolTip(row.get('error')or status)
        for c,name in self.cameras.items():
            path = row.get('images', {}).get(name)
            if path and (path != previous.get('images', {}).get(name) or self.item(i, c) is None):
                pixmap = thumbnail(path, 72, 56)
                item = QTableWidgetItem()
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                if not pixmap.isNull():
                    item.setData(Qt.ItemDataRole.DecorationRole, pixmap)
                self.setItem(i, c, item)
            elif not path and self.item(i, c) is not None:
                self.takeItem(i, c)
    def details(self,row,column=0):
        if 0<=row<len(self.rows):
            record=self.rows[row]
            raw_saved=record.get('phase')=='FAILED'and record.get('path')and(Path(record['path'])/'COMPLETE').is_file()
            if record.get('phase')not in(None,'REGISTERED')and record.get('status')!='SAVED'and not raw_saved:return
            try:
                dialog=ResultsDialog(record,self,python=self.python)
                try:
                    dialog.exec()
                finally:
                    dialog.deleteLater()
            except Exception as error:self.error.emit(str(error))
