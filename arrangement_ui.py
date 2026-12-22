"""Offline beat editor inside the existing desktop window. No audio/MIDI opens."""
from pathlib import Path
from functools import partial
import math

import numpy as np
from PySide6.QtCore import Qt, QRectF, QLineF, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QFont, QShortcut, QKeySequence
from PySide6.QtWidgets import (QDialog, QWidget, QVBoxLayout, QHBoxLayout, QPushButton,
    QLabel, QComboBox, QDoubleSpinBox, QFileDialog, QMessageBox, QScrollArea, QCheckBox)

from arrangement import Timeline, analyze, arrange, open_project, FolderRequired
from arrangement_to_live import export_arrangement, _sample
from arrangement_render import render_arrangement
from library import import_rekordbox_xml


class WaveLanes(QWidget):
    def __init__(self, editor):
        super().__init__()
        self.editor = editor
        self.rects = []
        self.anchor = None
        self.setMinimumHeight(322)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            self.paint(p, event.rect())
        finally:
            p.end()

    def paint(self, p, visible):
        e = self.editor
        W, H = self.width(), self.height()
        p.fillRect(self.rect(), QColor('#111818'))
        self.rects = []
        p.setFont(QFont('DotGothic16', 10))
        if not e.model:
            p.setPen(QColor('#b4c7b0'))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       e.trx('Drop tracks here or open a journal, JSON or ALS',
                             '曲をドロップ  /  演奏記録・JSON・ALS を開く'))
            return
        rows = e.rows
        scale = e.scale()
        height = (H-110)/2
        first = max(0, (visible.left()-48)/scale)
        last = (visible.right()+16)/scale
        step = 4
        while step*scale < 55:
            step *= 2
        for i in range(int(first//step), int(last//step)+1):
            beat = i*step
            x = round(48+beat*scale)
            p.setPen(QColor('#34413d'))
            p.drawLine(x, 24, x, H)
            p.setPen(QColor('#a0b4a5'))
            p.drawText(x+4, 18, str(1+beat//4))
        for j, deck in enumerate('AB'):
            p.setPen(QColor('#d6e5ce'))
            p.drawText(14, round(34+(j+.5)*height), deck)
        for i, t in enumerate(rows):
            start = t['start_beats']
            n = t['length_beats']
            x = 48+start*scale
            y = 30 + (0 if t['deck']=='A' else height)
            r = QRectF(x, y, n*scale, height-7)
            self.rects.append(r)
            if not r.intersects(QRectF(visible)):
                continue
            p.save()
            p.setClipRect(r)
            active = i == e.index
            ink = QColor('#102421' if active else '#a5c4b8')
            p.fillRect(r, QColor('#b6c8ad' if active else '#273e39'))
            p.setPen(ink)
            title = t.get('title') or Path(t['path']).stem
            p.drawText(round(x+8), round(y+19), f"{i+1:02d}   {title}    {t['bpm']:.1f}   {t.get('camelot') or ''}")
            samples = e.waves.get(t['path'])
            if samples is not None and len(samples):
                a = max(math.floor(x), visible.left())
                b = min(math.ceil(r.right()), visible.right()+1)
                xs = np.arange(a, b+1)
                sec = t.get('cue', 0)+(xs-x)/scale*60/t['bpm']
                if t.get('warp_points'):
                    source, beats = zip(*t['warp_points'])
                    sec = np.interp((xs-x)/scale+beats[0], beats, source)
                ids = np.clip((sec*len(samples)/t['duration']).astype(int), 0, len(samples)-1)
                mid = y + height*.54
                size = max(1, (height-54)/2)
                lines = []
                for xx, lo, hi in zip(xs, ids, ids[1:]):
                    peak = min(1., float(samples[lo:max(lo+1, hi)].max()))*size
                    lines.append(QLineF(float(xx), mid-peak, float(xx), mid+peak))
                p.drawLines(lines)
            p.setPen(QPen(QColor('#f1bb68'), 2))
            for side, origin, sign in [('in', x, 1), ('out', r.right(), -1)]:
                fade = t.get('fade_'+side+'_beats', 0)
                if not fade:
                    continue
                w = fade*scale*sign
                p.fillRect(QRectF(min(origin,origin+w), y, abs(w), height-7), QColor(240,184,90,32))
                p.drawLine(QLineF(origin,r.bottom()-2, origin+w,y+24))
                if side == 'in' and t.get('swap') is not None:
                    pos = origin+w*t['swap']/100
                    p.drawLine(QLineF(pos,y,pos,r.bottom()))
            p.setPen(QPen(QColor('#ecbc71' if active else '#698379'), 2 if active else 1))
            p.drawRect(r.adjusted(1, 1, -1, -1))
            p.restore()
        p.setPen(QColor('#93aa9e'))
        p.drawText(12, H-57, e.lane.currentText())
        points = e.model.data.get('envelopes', {}).get(e.lane_name(), [])
        if points:
            lo, hi = e.bounds()
            if e.lane.currentText() == 'TEMPO':
                lo,hi = min(v for _,v in points)-3,max(v for _,v in points)+3
            p.setPen(QPen(QColor('#dcb56e'), 1.5))
            prev = None
            for beat, value in points:
                px = 48+beat*scale
                py = H-10-(value-lo)*42/(hi-lo)
                if prev:
                    p.drawLine(QLineF(*prev,px,py))
                p.drawEllipse(QRectF(px-2,py-2,4,4))
                prev = px,py
        x = round(48+e.cursor.value()*scale)
        p.setPen(QPen(QColor('#f7efe1'), 1))
        p.drawLine(x,22,x,H)
        p.fillRect(x-4,22,9,5,QColor('#f7efe1'))

    def mousePressEvent(self, event):
        e = self.editor
        if not e.model or e.busy:
            return
        x = event.position().x()
        beat = (x-48)/e.scale()
        if event.position().y() > self.height()-78:
            points = e.model.data.get('envelopes',{}).get(e.lane_name(),[])
            if points:
                near = min(points,key=lambda pt: abs(pt[0]-beat))[0]
                if abs(near-beat)*e.scale() < 7:
                    e.cursor.setValue(near)
                    return
        e.cursor.setValue(e.snap_beat(beat))
        for i,r in enumerate(self.rects):
            if r.contains(event.position()):
                e.select(i)
                self.anchor = (i, x, e.rows[i]['start_beats'])
                break

    def mouseReleaseEvent(self, event):
        e = self.editor
        if self.anchor and not e.busy:
            i,x,origin = self.anchor
            self.anchor = None
            distance = event.position().x()-x
            if abs(distance)>5:
                e.do(lambda:e.model.update(i, start_beats=e.snap_beat(origin+distance/e.scale())))


class SetEditor(QDialog):
    def __init__(self, owner):
        super().__init__(owner)
        self.owner = owner
        self.model = None
        self.waves = {}
        self.index = 0
        self.busy = False
        self.xml = []
        screen = owner.screen().availableGeometry()
        self.resize(min(1220,screen.width()-30), min(720,screen.height()-60))
        self.setWindowTitle('MixAble   /   SET EDITOR')
        self.setModal(True)
        self.setAcceptDrops(True)
        self.setObjectName('setEditor')
        self.setStyleSheet("""
        QDialog#setEditor {background:#181e20; color:#dae6dd;}
        QDialog#setEditor QLabel {color:#b9c9c1; background:transparent;}
        QDialog#setEditor QPushButton {padding:5px 9px; background:#27312f; color:#d7e4d9;
          border:1px solid #495952; border-radius:3px; min-height:20px;}
        QDialog#setEditor QPushButton:hover {border:1px solid #bbd0b5;}
        QDialog#setEditor QPushButton:checked {background:#b6c8ad;color:#14271f;}
        QDialog#setEditor QPushButton:disabled {color:#78827e;}
        QDialog#setEditor QDoubleSpinBox, QDialog#setEditor QComboBox {background:#aebeaa;
          color:#16241d; padding:4px 5px; min-height:21px; border:1px solid #536759;}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18,15,18,14)
        layout.setSpacing(10)
        def row():
            bar = QHBoxLayout()
            bar.setSpacing(7)
            layout.addLayout(bar)
            return bar
        def btn(bar, label, callback):
            b = QPushButton(label)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False: self.do(callback))
            bar.addWidget(b)
            return b
        def spin(bar, label, low, high, default, step=1., decimals=2):
            bar.addWidget(QLabel(label))
            control = QDoubleSpinBox()
            control.setRange(low,high)
            control.setDecimals(decimals)
            control.setSingleStep(step)
            control.setValue(default)
            bar.addWidget(control)
            return control
        def combo(bar, values):
            control = QComboBox()
            control.addItems(values)
            bar.addWidget(control)
            return control
        t = self.trx
        bar = row()
        logo = QLabel('MixAble')
        logo.setStyleSheet('font-size:21px; font-weight:700;')
        bar.addWidget(logo)
        btn(bar, 'PERFORMANCE', self.reject)
        self.edit_tab = btn(bar, 'ARRANGEMENT', lambda:self.mode(False))
        self.auto_tab = btn(bar, 'AUTO MIX', lambda:self.mode(True))
        for tab in (self.edit_tab,self.auto_tab):
            tab.setCheckable(True)
        bar.addStretch()
        btn(bar,t('Open','開く'),self.open_file)
        btn(bar,t('Save as','別名保存'),self.save)
        btn(bar,'WAV',self.wav)
        btn(bar,'LIVE 10',self.als)
        bar = row()
        btn(bar,t('+ Tracks','＋ 曲を追加'),self.add)
        btn(bar,t('Set list','セットリスト'),self.from_list)
        btn(bar,'rekordbox XML',self.import_xml)
        bar.addStretch()
        self.undo = btn(bar,t('Undo','元に戻す'),lambda:self.model.undo())
        self.redo = btn(bar,t('Redo','やり直す'),lambda:self.model.redo())
        self.snap = combo(bar,['1 BEAT','1 BAR','OFF'])
        self.zoom = combo(bar,['FIT','2×','4×','8×','16×','32×'])
        self.zoom.currentIndexChanged.connect(self.resize_lanes)
        self.auto_box = QWidget()
        auto = QHBoxLayout(self.auto_box)
        auto.setContentsMargins(0,0,0,0)
        auto.addWidget(QLabel('MIX / BARS'))
        self.bars = combo(auto,['8','16','32','64'])
        self.bars.setCurrentText('32')
        self.swap = spin(auto,'LOW  %',10,90,50,5,0)
        self.order = QCheckBox(t('Suggest order','相性で並べ替え'))
        auto.addWidget(self.order)
        btn(auto,t('Arrange','自動配置'),self.generate)
        auto.addStretch()
        auto.addWidget(QLabel(t('Equal power   /   Low EQ swap','等パワー   /   低域の交代')))
        layout.addWidget(self.auto_box)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(False)
        self.view = WaveLanes(self)
        self.scroll.setWidget(self.view)
        layout.addWidget(self.scroll,1)
        bar = row()
        self.select_clip = combo(bar,[])
        self.select_clip.setMinimumContentsLength(19)
        self.select_clip.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.select_clip.setMaximumWidth(212)
        self.select_clip.activated.connect(self.select)
        self.start = spin(bar,t('Start','開始拍'),0,1e7,0,1,4)
        self.length = spin(bar,t('Beats','長さ'),.0001,1e6,4,1,4)
        self.cue = spin(bar,'CUE / s',0,1800,0,.1,4)
        self.gain = spin(bar,'dB',-24,6,0,.5)
        self.apply_button = btn(bar,t('Apply','適用'),self.apply)
        self.dup = btn(bar,t('Duplicate','複製'),self.duplicate)
        bar = row()
        self.cursor = spin(bar,t('Cursor','カーソル拍'),0,1e7,0,1,5)
        self.cursor.valueChanged.connect(self.show_value)
        self.split_button = btn(bar,t('Split','分割'),self.split)
        self.lane = combo(bar,['VOLUME','GAIN','EQ HIGH','EQ MID','EQ LOW','FILTER','MASTER','TEMPO'])
        self.lane.currentIndexChanged.connect(self.show_value)
        self.value = spin(bar,t('Value','値'),0,2,1,.05,3)
        self.write = btn(bar,t('Set point','点を追加'),lambda:self.point(self.value.value()))
        self.remove = btn(bar,t('Remove point','点を削除'),lambda:self.point(None))
        bar.addStretch()
        self.range_only = QCheckBox(t('WAV: selected transition','WAVは選択したつなぎのみ'))
        bar.addWidget(self.range_only)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setMaximumHeight(58)
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.note)
        self.hotkeys = []
        for key,button in [('Ctrl+Z',self.undo),('Ctrl+Y',self.redo),('Ctrl+D',self.dup)]:
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(button.click)
            self.hotkeys.append(shortcut)
        self.mode(False)
        self.refresh()
        self.status()

    def trx(self,en,jp):
        return jp if self.owner.lang=='jp' else en

    @property
    def rows(self):
        return self.model.data['tracks'] if self.model else []

    def mode(self, auto):
        self.auto_box.setVisible(auto)
        self.auto_tab.setChecked(auto)
        self.edit_tab.setChecked(not auto)
        QTimer.singleShot(0,self.resize_lanes)

    def resize_lanes(self,*_):
        area = self.scroll.viewport()
        self.view.resize(min(32000,max(280,area.width()-2)*2**self.zoom.currentIndex()),
                         max(322,area.height()-4))
        self.view.update()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'view'):
            self.resize_lanes()

    def scale(self):
        last = max((t['start_beats']+t['length_beats'] for t in self.rows),default=1)
        return (self.view.width()-64)/max(1,last)

    def snap_beat(self,x):
        step = (1,4,0)[self.snap.currentIndex()]
        return max(0.,round(x/step)*step if step else round(x,2))

    def lane_name(self):
        k = self.lane.currentText().lower().replace(' ','_')
        return k if k in ('master','tempo') or not self.rows else k+'_'+self.rows[self.index]['deck']

    def bounds(self):
        return {'FILTER':(20.,20000.),'TEMPO':(20.,999.)}.get(self.lane.currentText(),(0.,2.))

    def show_value(self,*_):
        if not hasattr(self,'value'):
            return
        self.value.setRange(*self.bounds())
        self.value.setSingleStep({'FILTER':100.,'TEMPO':.1}.get(self.lane.currentText(),.05))
        if self.model:
            key = self.lane_name()
            pts = self.model.data.get('envelopes',{}).get(key)
            val = self.model.data['tempo'] if key=='tempo' else 20000. if key.startswith('filter_') else 1.
            if pts:
                val = _sample([tuple(v) for v in pts],self.cursor.value())
            self.value.setValue(val)
        self.view.update()

    def select(self, index):
        if self.busy:
            return
        self.index = index
        self.refresh()

    def refresh(self):
        self.select_clip.clear()
        self.index = min(max(0,self.index), max(0,len(self.rows)-1))
        for i,t in enumerate(self.rows):
            self.select_clip.addItem(f"{i+1:02d}   {t['deck']}   {t.get('title') or Path(t['path']).stem}")
        self.select_clip.setCurrentIndex(self.index)
        self.undo.setEnabled(bool(self.model and self.model.past))
        self.redo.setEnabled(bool(self.model and self.model.future))
        for w in (self.apply_button,self.dup,self.split_button,self.write,self.remove):
            w.setEnabled(bool(self.rows))
        if self.rows:
            t = self.rows[self.index]
            self.select_clip.setToolTip(self.select_clip.currentText())
            self.fields = dict(start_beats=self.start, length_beats=self.length, cue=self.cue, gain=self.gain)
            self.original = {}
            for name,widget in self.fields.items():
                widget.setValue(t.get(name,0))
                self.original[name] = widget.value()
            self.show_value()
        self.view.update()

    def status(self, text=''):
        warnings = self.model.data.get('warnings',[]) if self.model else []
        if self.model:
            header = f"{len(self.rows):02d}   CLIPS     /     {self.model.data['tempo']:.2f}   BPM"
        else:
            header = self.trx('Offline editor','オフライン編集')
        self.note.setToolTip('\n'.join(map(str, warnings)))
        if warnings:
            header += f'    /    ⚠ {len(warnings)}    {str(warnings[0])[:70]}'
        self.note.setText(header + ('\n'+text if text else ''))

    def do(self, callback):
        if self.busy:
            return
        try:
            before = self.model.data if self.model else None
            callback()
            if before is not (self.model.data if self.model else None):
                self.refresh()
                self.status()
        except Exception as ex:
            self.status(str(ex))

    def job(self, action, finish):
        if self.busy:
            return
        task = self.owner.pool.submit(action)
        self.busy = True
        self.setEnabled(False)
        self.status(self.trx('Processing…','処理中…'))
        def poll():
            if not task.done():
                return
            self.poller.stop()
            self.poller.deleteLater()
            self.busy = False
            self.setEnabled(True)
            self.do(lambda:finish(task.result()))
        self.poller = QTimer(self)
        self.poller.timeout.connect(poll)
        self.poller.start(70)

    def closeEvent(self,event):
        if self.busy:
            event.ignore()
        else:
            super().closeEvent(event)

    def reject(self):
        if not self.busy:
            super().reject()

    def apply(self):
        changes = {k:w.value() for k,w in self.fields.items() if w.value()!=self.original[k]}
        if changes:
            self.model.update(self.index, **changes)

    def split(self):
        self.model.split(self.index,self.snap_beat(self.cursor.value()))
        self.index += 1

    def duplicate(self):
        self.model.duplicate(self.index)
        self.index = len(self.rows)-1

    def point(self,value):
        key = self.lane_name()
        at = self.cursor.value()
        # A recorded point can have much higher precision than its displayed beat.
        points = self.model.data.get('envelopes',{}).get(key,[])
        if points:
            near = min(points,key=lambda p: abs(p[0]-at))[0]
            if abs(near-at) <= .5*10**-self.cursor.decimals():
                at = near
        self.model.point(key,at,value)

    def settings(self):
        return dict(bars=int(self.bars.currentText()), swap=self.swap.value(),
                    reorder=self.order.isChecked())

    def generate(self):
        if not self.model:
            self.from_list()
            return
        self.model.regenerate(**self.settings())
        self.index = 0

    def install(self, result):
        data, waves = result
        self.model = Timeline(data)
        self.index = 0
        self.waves = waves
        self.cursor.setValue(0)
        self.refresh()
        self.status()

    def append_paths(self, paths):
        if not paths:
            return
        def received(result):
            extra, waves = result
            if self.model:
                self.model.regenerate(extra, **self.settings())
                self.waves.update(waves)
            else:
                self.install((arrange(extra, **self.settings()), waves))
            self.mode(True)
        if self.model and not self.confirm():
            return
        self.job(partial(analyze,paths,self.owner.cache,self.xml),received)

    def confirm(self):
        return QMessageBox.question(self,'MixAble',
            self.trx('Replace the current layout? Save any edits first.',
                     '現在の配置を置き換えます。必要な編集は先に別名保存してください。続けますか？'),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes

    def add(self):
        paths,_ = QFileDialog.getOpenFileNames(self,'MixAble','','Audio (*.wav *.mp3 *.aiff *.aif *.flac)')
        self.append_paths(paths)

    def import_xml(self):
        path,_ = QFileDialog.getOpenFileName(self,'rekordbox','','XML (*.xml)')
        if path:
            def apply_index(records):
                self.xml = records
                self.status(str(len(records))+self.trx(
                    ' entries indexed. Add the matching files to use their BPM and Hot Cue A.',
                    ' 件を索引化。対象の曲を追加すると BPM と HOT CUE A を使います。'))
            self.job(partial(import_rekordbox_xml,path), apply_index)

    def from_list(self):
        paths = [t['path'] for t in (self.owner.setlist_data or {}).get('tracks',[]) if t.get('path')]
        if not paths:
            paths = [d['track'].path for d in self.owner.engine.decks if d.get('track')]
        if not paths:
            raise ValueError(self.trx('No local tracks','セットリストとデッキに音源がありません'))
        self.append_paths(paths)

    def open_file(self):
        if self.model and not self.confirm():
            return
        path,_ = QFileDialog.getOpenFileName(self,'MixAble','','Arrangement (*.json *.jsonl *.als)')
        if not path:
            return
        folder = Path(path).parent
        def complete(result):
            if result is None:
                chosen = QFileDialog.getExistingDirectory(self,self.trx('Original tracks','元音源のフォルダー'),str(folder))
                if chosen:
                    self.job(partial(open_project,path,self.owner.cache,chosen),self.install)
            else:
                self.install(result)
        def read():
            try:
                return open_project(path,cache)
            except FolderRequired:
                return None
        cache = self.owner.cache
        self.job(read,complete)

    def require_data(self):
        if not self.rows:
            raise ValueError(self.trx('Open a project or add tracks first','演奏記録を開くか、曲を追加してください'))

    def save(self):
        self.require_data()
        path,_ = QFileDialog.getSaveFileName(self,'MixAble','MixAble-set.json','JSON (*.json)')
        if path:
            self.job(partial(self.model.save,path),lambda _:self.status(self.trx('Saved  ','保存完了  ')+path))

    def wav(self):
        self.require_data()
        first, last = 0,None
        if self.range_only.isChecked():
            selected = self.rows[self.index]
            first = selected['start_beats']
            last = first+selected.get('fade_in_beats',0)
            if last==first:
                last = first+selected['length_beats']
                first = last-selected.get('fade_out_beats',0)
            if last<=first:
                raise ValueError(self.trx('No fade on this clip','この曲にフェードがありません'))
        folder = QFileDialog.getExistingDirectory(self,self.trx('New WAV folder','WAV の保存先'))
        if folder:
            def done(result):
                self.status(f"WAV   /   {result['frames']/48000:.2f} s    {folder}   "+
                            ' '.join(str(w) for w in result['warnings'] if w not in self.model.data.get('warnings',[])))
            self.job(partial(render_arrangement,self.model.data,folder,first,last),done)

    def als(self):
        self.require_data()
        template,_ = QFileDialog.getOpenFileName(self,'Live 10  /  Template','','Live Set (*.als)')
        if template:
            path,_ = QFileDialog.getSaveFileName(self,'Live 10  /  Export','MixAble-set.als','Live Set (*.als)')
            if path:
                self.job(partial(export_arrangement,self.model.data,template,path),
                         lambda _:self.status(self.trx('ALS saved. Verify in Live 10.','ALS 保存完了。Live 10 での互換性は未確認です。')))

    def dragEnterEvent(self,event):
        if event.mimeData().hasUrls() and not self.busy:
            event.acceptProposedAction()

    def dropEvent(self,event):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        if paths and not self.busy:
            event.acceptProposedAction()
            self.do(lambda:self.append_paths(paths))

    def hardware(self,intent):
        from PySide6.QtWidgets import QApplication
        if self.busy or QApplication.activeModalWidget() is not self:
            return
        kind = intent[0]
        if kind == 'load_row':
            self.mode(bool(intent[1]))
        elif kind == 'browse' and self.rows:
            self.select(self.index+intent[1])
            self.cursor.setValue(self.rows[self.index]['start_beats'])
        elif kind in ('jog_top','jog_side'):
            step = (1.,4.,.01)[self.snap.currentIndex()]
            self.cursor.setValue(self.cursor.value()-step*intent[2])
            self.scroll.ensureVisible(round(48+self.cursor.value()*self.scale()),100)
        elif kind == 'pad':
            if intent[2]==6:
                self.do(self.generate if self.auto_tab.isChecked() else self.from_list)
            else:
                [self.split_button,self.dup,self.undo,self.redo,self.write][intent[2]-1].click()
        elif kind in ('knob','volume','master','tempo') and self.rows:
            # Changing a knob only stages a point. Pad 5 commits it.
            from midi_input import centre_value, linear_value
            if kind not in ('master','tempo') and 'AB'[intent[1]]!=self.rows[self.index]['deck']:
                return
            lane = intent[2] if kind=='knob' else kind
            raw = intent[-1]
            if lane=='filter':
                side = self.model.data.get('filter_sides',{}).get('AB'[intent[1]],'lp')
                if side=='both' or 'filter_type_'+self.rows[self.index]['deck'] in self.model.data.get('envelopes',{}):
                    self.status(self.trx('Edit mixed filter types in Live','LP/HPの混在はLiveで編集してください'))
                    return
                v = centre_value(raw)
                new = 20*200**max(0,2*v-1) if side=='hp' else 100*200**min(1,2*v)
            elif kind=='knob':
                new = centre_value(raw)*2
            elif kind=='tempo':
                new = self.model.data['tempo']+(centre_value(raw)-.5)*12
            else:
                new = linear_value(raw)
            self.lane.setCurrentText(lane.upper().replace('_',' '))
            self.value.setValue(new)
            self.status(self.trx('PAD 5   /   Write point','PAD 5   /   この点を記録'))
