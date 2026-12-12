"""P0 acoustic regressions: fidelity, not merely finite/nonzero playback."""
import math
from types import SimpleNamespace
import numpy as np
import pytest
import soundfile as sf
from scipy.signal import chirp, resample_poly, firwin

from engine import Engine, RATE, Track, load_track
from audio_diagnostics import AudioTelemetry, DeviceCallback, StereoFIFO, prepare_original
from app import _NativeRateCallback


def render_audio(audio, chunks=(512,), key_lock=True):
    eng = Engine()
    eng.auto_sync = False
    eng.cross = eng._cur['cross'] = 0
    eng.command('load', 0, Track('quality', audio, np.zeros(1), 120, 1))
    eng.command('key_lock', 0, key_lock)
    eng.command('play', 0, True)
    blocks, offset, index = [], 0, 0
    while offset < len(audio):
        count = min(chunks[index % len(chunks)], len(audio) - offset)
        blocks.append(eng.render(count))
        offset += count
        index += 1
    return np.concatenate(blocks), eng


def tone_residual_db(x, rate, frequency):
    """Sine-fit THD+N for a known-frequency generated tone (DC excluded)."""
    t = np.arange(len(x), dtype=np.float64) / rate
    basis = np.column_stack((np.sin(2*np.pi*frequency*t),
                             np.cos(2*np.pi*frequency*t), np.ones(len(t))))
    fitted = basis @ np.linalg.lstsq(basis, x.astype(np.float64), rcond=None)[0]
    return 10*np.log10((np.mean((x-fitted)**2)+1e-30) / (np.mean(fitted**2)+1e-30))


@pytest.mark.parametrize('kind', ['silence', '440', '1000', 'sweep', 'impulse', 'stereo', 'transients'])
def test_default_unity_playback_preserves_every_source_sample(kind):
    n = RATE * 2
    t = np.arange(n) / RATE
    audio = np.zeros((n, 2), np.float32)
    if kind in ('440', '1000'):
        audio[:] = (.25*np.sin(2*np.pi*int(kind)*t))[:, None]
    elif kind == 'sweep':
        audio[:] = (.25*chirp(t, 30, t[-1], 20000, method='logarithmic'))[:,None]
    elif kind == 'impulse':
        audio[[0, 511, 512, 16383, 16384, n-1], 0] = .7
    elif kind == 'stereo':
        audio[:, 0] = .25*np.sin(2*np.pi*440*t)
        audio[:, 1] = .25*np.sin(2*np.pi*1000*t)
    elif kind == 'transients':
        audio[:] = np.random.default_rng(123).uniform(-.8, .8, audio.shape)
    for chunks in [(512,), (1, 7, 256, 557, 1024, 63)]:
        result, engine = render_audio(audio, chunks)
        # Covers DC, channel isolation, boundary samples, pitch, duration,
        # duplicates/drops and the first/last samples (not just the middle).
        np.testing.assert_array_equal(result, audio)
        assert engine.decks[0]['position'] == n
        assert engine.overloads == 0
    if kind in ('440', '1000'):
        assert tone_residual_db(result[:,0], RATE, int(kind)) < -130


@pytest.mark.parametrize('rate', [44100, 48000])
@pytest.mark.parametrize('fmt,subtype', [('WAV','PCM_16'), ('WAV','PCM_24'), ('WAV','PCM_32'), ('FLAC','PCM_24'), ('MP3',None)])
def test_decode_original_and_dj_path_against_reference_conversion(tmp_path, rate, fmt, subtype):
    t = np.arange(rate) / rate
    audio = np.column_stack((.25*np.sin(2*np.pi*440*t), .2*np.sin(2*np.pi*1000*t)))
    path = tmp_path / ('quality.' + fmt.lower())
    sf.write(path, audio, rate, format=fmt, subtype=subtype)
    before = path.read_bytes()
    decoded, source_rate = sf.read(path, dtype='float32', always_2d=True)
    direct = prepare_original(path, source_rate)
    direct.level = 1
    rendered = np.empty_like(decoded)
    direct.render(rendered)
    np.testing.assert_array_equal(rendered, decoded)
    assert direct.finished
    track = load_track(path)
    assert track.source_rate == source_rate
    g = math.gcd(source_rate, RATE)
    up,down=RATE//g,source_rate//g
    h=firwin(96*max(up,down)+1,1/max(up,down),window=('kaiser',12)) if up!=down else None
    reference = (resample_poly(decoded, up, down, window=h).astype('float32')
                 if source_rate != RATE else decoded)
    np.testing.assert_array_equal(track.audio, reference)
    actual, _ = render_audio(track.audio)
    np.testing.assert_array_equal(actual, reference)
    assert path.read_bytes() == before


def test_original_converts_only_once_and_routes_without_dj_processing(tmp_path):
    t = np.arange(48000)/48000
    x = np.column_stack((.25*np.sin(2*np.pi*440*t), np.zeros(len(t)))).astype('float32')
    path = tmp_path / 'source.wav'
    sf.write(path,x,48000,subtype='FLOAT')
    original = prepare_original(path,44100)
    original.level, original.bus = 1, 2
    expected = resample_poly(x,147,160,window=firwin(96*160+1,1/160,window=('kaiser',12))).astype('float32')
    calls = []
    owner = SimpleNamespace(audio_telemetry=AudioTelemetry(), diagnostic_original=original,
                            engine=SimpleNamespace(apply_pending=lambda:None))
    cb = DeviceCallback(lambda *args:calls.append(True),owner,44100)
    out = np.full((len(expected),4),np.nan,np.float32)
    cb(out,len(out),None,None)
    assert not calls  # Neither engine DSP nor 48->44.1 streaming SRC ran.
    np.testing.assert_array_equal(out[:,2:],expected)
    np.testing.assert_array_equal(out[:,:2],0)
    assert owner.audio_telemetry.nonfinite == 0


def test_nonfinite_source_is_silenced_before_resampling(tmp_path):
    path = tmp_path/'invalid.wav'
    x = np.zeros((44100,2),np.float32)
    x[100:103,0] = [np.nan,np.inf,-np.inf]
    sf.write(path,x,44100,subtype='FLOAT')
    track = load_track(path)
    original = prepare_original(path,48000)
    assert track.invalid_samples == original.invalid_samples == 3
    assert not track.audio.any() and not original.audio.any()


@pytest.mark.parametrize('freq', [440, 1000])
def test_streaming_48_to_441_preserves_tone_and_separate_channels(freq):
    cursor = 0
    def source(out,n,*_):
        nonlocal cursor
        t=(cursor+np.arange(n))/48000
        out.fill(0)
        out[:,0]=.25*np.sin(2*np.pi*freq*t)
        out[:,2]=.125
        cursor+=n
    cb=_NativeRateCallback(source,48000,44100,4)
    pieces=[]
    remaining=44100*2
    chunks=[1,17,256,511,557,1024]
    i=0
    while remaining:
        n=min(chunks[i%len(chunks)],remaining)
        block=np.empty((n,4),np.float32)
        cb(block,n,None,None)
        pieces.append(block)
        remaining-=n
        i+=1
    y=np.concatenate(pieces)
    assert cursor==96000
    assert not y[:,1].any() and not y[:,3].any()
    np.testing.assert_allclose(y[128:,2],.125,atol=1e-6)
    # A streaming FIR can change the gain slightly, but should not
    # introduce harmonic/noise components or block-size-dependent glitches.
    assert tone_residual_db(y[44100:,0],44100,freq)<-100
    assert abs(np.mean(y[44100:,0]))<1e-6


def test_final_boundary_counts_and_silences_nonfinite_or_exceptions():
    owner=SimpleNamespace(audio_telemetry=AudioTelemetry())
    def bad(out,*_):
        out[:]=np.nan
    output=np.empty((16,2),np.float32)
    DeviceCallback(bad,owner,48000)(output,16,None,SimpleNamespace(output_underflow=True))
    assert not output.any()
    assert owner.audio_telemetry.nonfinite==32
    assert owner.audio_telemetry.underflows==1
    def fails(*_):
        raise ValueError('test failure')
    DeviceCallback(fails,owner,48000)(output,16,None,None)
    assert not output.any()
    assert owner.audio_telemetry.exceptions==1


@pytest.mark.parametrize('reason', ['generation', 'closing', 'close_failed'])
def test_retired_callback_is_silent_and_cannot_consume_engine_commands(reason):
    calls = []
    owner = SimpleNamespace(audio_telemetry=AudioTelemetry(), _audio_generation=3)
    callback = DeviceCallback(lambda *args: calls.append(True), owner, 44100)
    if reason == 'generation':
        owner._audio_generation += 1
    elif reason == 'closing':
        owner._closing = True
    else:
        owner._audio_close_failed = True
    out = np.full((257, 4), np.nan, np.float32)
    callback(out, len(out), None, None)
    np.testing.assert_array_equal(out, 0)
    assert calls == []
    assert owner.audio_telemetry.snapshot()['quiesced_callbacks'] == 1


def test_retirement_during_a_block_mutes_it_and_cannot_revive_old_callback():
    owner = SimpleNamespace(audio_telemetry=AudioTelemetry(), _audio_generation=1)
    calls = []
    def retiring(out, *args):
        calls.append(True)
        owner._audio_generation += 1
        out.fill(.25)
    old = DeviceCallback(retiring, owner, 48000)
    out = np.empty((256, 2), np.float32)
    old(out, len(out), None, None)
    np.testing.assert_array_equal(out, 0)
    current = DeviceCallback(lambda out, *args: out.fill(.1), owner, 48000)
    current(out, len(out), None, None)
    np.testing.assert_array_equal(out, np.float32(.1))
    old(out, len(out), None, None)
    np.testing.assert_array_equal(out, 0)
    assert calls == [True]


def test_streaming_resampler_rejects_out_of_band_alias_fft():
    cursor=0
    def source(out,n,*_):
        nonlocal cursor
        out[:]=(.25*np.sin(2*np.pi*23000*(cursor+np.arange(n))/48000))[:,None]
        cursor+=n
    cb=_NativeRateCallback(source,48000,44100,2)
    pieces=[]
    for _ in range(2*441):
        block=np.empty((100,2),np.float32)
        cb(block,100,None,None);pieces.append(block)
    y=np.concatenate(pieces)[44100:,0]
    spectrum=2*np.abs(np.fft.rfft(y))/len(y)
    # 23 kHz input would fold to 21.1 kHz without an anti-alias filter.
    assert 20*np.log10(max(spectrum.max(),1e-20)/.25)<-100


def test_offline_resampler_preserves_near_nyquist_tone():
    from audio_resampling import convert_audio
    t=np.arange(44100*3)/44100
    x=(.25*np.sin(2*np.pi*20000*t)).astype('float32')[:,None]
    y=convert_audio(x,44100,48000)[48000:96000,0]
    assert tone_residual_db(y,48000,20000)<-110


def test_batched_waveform_retains_per_pixel_peaks():
    from app import _wave_columns_image,COLOR_LCD_INK
    from PySide6.QtGui import QImage,QPainter,QColor,QPen
    cols=np.array([0,.2,.9,1,.1,.7,.01,0],np.float32)
    height,mid,scale,played=41,20,16,4
    result=_wave_columns_image(cols,height,mid,scale,played)
    reference=QImage(len(cols),height,QImage.Format.Format_RGBA8888)
    reference.fill(QColor(0,0,0,0))
    p=QPainter(reference)
    for x,value in enumerate(cols):
        p.setPen(QPen(QColor(COLOR_LCD_INK) if x<played else QColor(34,43,28,100),1))
        radius=int(value*scale)
        p.drawLine(x,mid-radius,x,mid+radius)
    p.end()
    actual=np.asarray(result.bits()).reshape(height,len(cols),4)
    expected=np.asarray(reference.bits()).reshape(height,len(cols),4)
    np.testing.assert_array_equal(actual[:,:,3],expected[:,:,3])
    np.testing.assert_allclose(actual[expected[:,:,3]>0],expected[expected[:,:,3]>0],atol=1)


def test_cue_fifo_preserves_partial_blocks_and_wraps_without_loss():
    fifo=StereoFIFO(17)
    source=np.column_stack((np.arange(40),-np.arange(40))).astype('float32')
    produced=consumed=0
    collected=[]
    for write_n,read_n in [(7,3),(8,9),(10,6),(9,12),(6,10)]:
        fifo.write(source[produced:produced+write_n])
        produced+=write_n
        out=np.empty((read_n,2),np.float32)
        fifo.read_into(out)
        consumed+=read_n
        collected.append(out)
    np.testing.assert_array_equal(np.concatenate(collected),source)
    assert produced==consumed==40
    assert fifo.dropped_frames==fifo.missing_frames==0


def test_cue_fifo_reports_both_underflow_and_overflow():
    fifo=StereoFIFO(8)
    fifo.write(np.ones((10,2),np.float32))
    out=np.empty((12,2),np.float32)
    assert fifo.read_into(out)==8
    assert fifo.dropped_frames==2 and fifo.missing_frames==4
    assert fifo.overruns==fifo.underruns==1
    assert not out[8:].any()


def test_paired_cue_endpoint_does_not_consume_original_player(tmp_path):
    path=tmp_path/'x.wav'
    sf.write(path,np.ones((100,2),np.float32)*.1,48000,subtype='FLOAT')
    original=prepare_original(path,48000)
    owner=SimpleNamespace(audio_telemetry=AudioTelemetry(),audio_cue_telemetry=AudioTelemetry(),
                          diagnostic_original=original)
    out=np.ones((16,2),np.float32)
    DeviceCallback(lambda out,*_:out.fill(0),owner,48000,cue_endpoint=True)(out,16,None,None)
    assert original.position==0 and not out.any()
    assert owner.audio_telemetry.count==0 and owner.audio_cue_telemetry.count==1


def test_eq_filter_gain_states_do_not_depend_on_block_boundaries():
    rng=np.random.default_rng(7)
    audio=rng.uniform(-.15,.15,(RATE,2)).astype('float32')
    def processed(chunks):
        e=Engine();e.auto_sync=False;e.cross=e._cur['cross']=0
        e.command('load',0,Track('source',audio,np.zeros(1),120,1))
        for action,value in [('eq_low',.3),('eq_mid',.6),('eq_high',.4),('filter',.3),('gain',1.1)]:
            e.command(action,0,value)
        e.command('play',0,True)
        blocks=[];offset=i=0
        while offset<len(audio):
            n=min(chunks[i%len(chunks)],len(audio)-offset)
            blocks.append(e.render(n));offset+=n;i+=1
        return np.concatenate(blocks)
    np.testing.assert_allclose(processed([1,17,256,557]),processed([512]),atol=2e-7)


def test_diagnostics_dialog_prepares_original_without_mutating_performance(tmp_path, monkeypatch):
    import app as appmod
    from audio_diagnostic_ui import AudioDiagnosticDialog
    from PySide6.QtWidgets import QApplication
    from concurrent.futures import Future
    qapp=QApplication.instance() or QApplication([])
    monkeypatch.setenv('LOCALAPPDATA',str(tmp_path))
    win=appmod.Window(audio=False)
    path=tmp_path/'tone.wav'
    sf.write(path,np.ones((4800,2),np.float32)*.1,48000,subtype='FLOAT')
    track=load_track(path)
    win.loaded(0,track,'')
    win.engine.apply_pending()
    win.stream=SimpleNamespace(active=True,channels=4,samplerate=44100,latency=.01,
                               blocksize=256,stop=lambda:None,close=lambda:None)
    original=prepare_original(path,44100)
    future=Future();future.set_result(original)
    monkeypatch.setattr(win.pool,'submit',lambda *a:future)
    dialog=AudioDiagnosticDialog(win)
    try:
        before=(win.engine.auto_sync,win.engine.decks[0]['key_lock'],win.engine.decks[0]['rate'])
        clock=win.engine.frame
        dialog.start_original();dialog.refresh()
        assert win.diagnostic_original is original
        output=np.empty((256,4),np.float32)
        DeviceCallback(win.callback_cue4,win,44100)(output,256,None,None)
        assert win.engine.frame==clock
        assert (win.engine.auto_sync,win.engine.decks[0]['key_lock'],win.engine.decks[0]['rate'])==before
        np.testing.assert_array_equal(output[:,:2],original.audio[:256]*.25)
        assert not output[:,2:].any()
        dialog.stop_original()
        assert win.diagnostic_original is None and not win._diagnostic_busy
    finally:
        dialog.close();win.close()
