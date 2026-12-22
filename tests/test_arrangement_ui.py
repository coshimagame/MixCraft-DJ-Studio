"""Run the desktop dialog only on the isolated CI runner."""
import os
from pathlib import Path
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import Qt
import numpy as np
import soundfile as sf
import app
from arrangement import arrange, peaks_for


def demo(tmp_path):
    clips = []
    for i, (name,key) in enumerate([('Vesper','8A'),('Low Tide','9A'),('Silhouette','9B'),('After Hours','10B')]):
        path = tmp_path/(name+'.wav')
        t = np.arange(8000*188)/8000
        beat = (t*2)%1
        u = (t/16+i*.25)%1
        pulse = np.exp(-beat*7)
        x = (.3+.6*np.sin(np.pi*t/188)**2) * (
            .27*np.sin(2*np.pi*132*t)+.26*np.cos(2*np.pi*70*t)*pulse+
            .42*np.cos(2*np.pi*45*t)*(1-u))
        sf.write(path,x,8000)
        clips.append(dict(path=str(path),title=name,bpm=120,camelot=key,duration=188,
                          confidence=.9,downbeat_known=True))
    p = arrange(clips)
    return p, peaks_for(p)


def test_editing_reuses_the_original_window_and_restores_performance(tmp_path,monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA',str(tmp_path))
    qt = QApplication.instance() or QApplication([])
    win = app.Window(audio=False)
    win.setStyleSheet(app.STYLE)
    win.resize(1440,960)
    try:
        win.stream = object()
        win.open_editor()
        assert win.set_editor is None
        win.stream = None
        win._recording = True
        win.open_editor()
        assert win.set_editor is None
        win._recording = False
        win.editor_button.click()
        editor = win.set_editor
        assert editor is not None and win._edit_session is not None
        assert win._audio_action_blocked()
        assert editor.bars.currentText()=='32'
        editor.resize(1320,760)
        editor.install(demo(tmp_path))
        editor.cursor.setValue(305)
        editor.lane.setCurrentText('EQ LOW')
        for at,v in [(232,1),(301,.9),(316,.2),(372,.05),(486,.1),(506,1)]:
            editor.model.point('eq_low_A',at,v)
        editor.refresh()
        win.midi.route(('note',0,11,127))
        assert win.midi._queue==type(win.midi._queue)()
        win.engine.apply_pending()
        assert not win.engine.decks[0]['playing']
        win.midi.route(('cc',6,64,1))
        gen,intent = win.midi._queue.popleft()
        assert intent[0]=='edit'
        qt.processEvents()
        win.midi._dispatch_gui(intent)
        assert editor.index == 1
        editor.select(0)
        editor.cursor.setValue(305)
        editor.hardware(('knob',0,'eq_low',64))
        editor.hardware(('pad',0,5))
        assert dict(editor.model.data['envelopes']['eq_low_A'])[305]==1
        editor.undo.click()
        assert 305 not in dict(editor.model.data['envelopes']['eq_low_A'])
        editor.mode(False)
        for view in ('arrangement','auto-mix'):
            if view=='auto-mix':
                editor.auto_tab.click()
            qt.processEvents()
            editor.resize_lanes()
            qt.processEvents()
            if os.environ.get('MIXABLE_CI_EVIDENCE'):
                folder = Path(os.environ['MIXABLE_CI_EVIDENCE'])
                folder.mkdir(parents=True,exist_ok=True)
                assert editor.grab().save(str(folder/(view+'.png')))
        editor.model.point('eq_low_A',305.123456789,.5)
        editor.cursor.setValue(305.123456789)
        editor.remove.click()
        assert 305.123456789 not in dict(editor.model.data['envelopes']['eq_low_A'])
        editor.cursor.setValue(80)
        editor.split_button.click()
        assert len(editor.rows)==5
        editor.dup.click()
        assert len(editor.rows)==6
        editor.undo.click()
        assert len(editor.rows)==5
        editor.reject()
        assert win._edit_session is None
        win.open_editor()
        assert len(win.set_editor.rows)==5
        prev = editor.index
        win.midi._dispatch_gui(intent)
        assert editor.index==prev
        assert win.midi.backend is None and app.sd is None
    finally:
        win.stream = None
        if win.set_editor is not None:
            win.set_editor.reject()
        win.close()
