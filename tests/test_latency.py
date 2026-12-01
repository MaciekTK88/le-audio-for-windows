import numpy as np

from leaudio import latency

RATE = 48000


def test_click_waveform():
    wave = latency.click_waveform(RATE)
    assert len(wave) == 240  # 5 ms
    assert 0.45 < np.abs(wave).max() <= 0.5
    assert abs(wave[0]) < 0.01 and abs(wave[-1]) < 0.01  # ramps


def test_timeline_uses_least_delayed_block():
    timeline = latency.Timeline(RATE)
    for k, jitter in enumerate([0.004, 0.0, 0.002, 0.009]):
        n_end = (k + 1) * 480
        timeline.add_block(n_end, 10.0 + n_end / RATE + jitter)
    assert abs(timeline.t0 - 10.0) < 1e-9
    assert abs(timeline.time(RATE) - 11.0) < 1e-9


def test_onset_detector_across_blocks_with_refractory():
    detector = latency.OnsetDetector(RATE, threshold=0.05, refractory_s=0.2)
    signal = np.zeros(RATE * 2, dtype=np.float32)
    wave = latency.click_waveform(RATE)
    for start in (1000, 1100, 30000, 70000):  # 1100 is inside the refractory time
        signal[start : start + len(wave)] += wave
    for i in range(0, len(signal), 360):
        detector.feed(signal[i : i + 360])
    assert len(detector.onsets) == 3
    assert abs(detector.onsets[0] - 1000) < 30
    assert abs(detector.onsets[1] - 30000) < 30


def test_click_player_renders_clicks_across_blocks():
    player = latency.ClickPlayer(None, None, {"maxOutputChannels": 2}, RATE, clicks=2,
                                 interval_s=0.5, lead_s=0.01)
    blocks = [player._render(n, 120) for n in range(0, RATE, 120)]
    out = np.concatenate(blocks)
    starts = [480, 480 + 24000]
    for s in starts:
        assert np.abs(out[s : s + 240]).max() > 0.4
    assert np.abs(out[1000:20000]).max() == 0.0


def make_mic_signal(click_times, delay_s, seconds, gain=0.05, noise=0.002, seed=1):
    rng = np.random.default_rng(seed)
    signal = (noise * rng.standard_normal(int(seconds * RATE))).astype(np.float32)
    wave = latency.click_waveform(RATE) * gain / 0.5
    for t in click_times:
        start = int((t + delay_s) * RATE)
        signal[start : start + len(wave)] += wave
    return signal


def test_mic_onsets_find_delayed_clicks_in_noise():
    clicks = [1.5 + 0.8 * k for k in range(5)]
    signal = make_mic_signal(clicks, delay_s=0.083, seconds=6)
    timeline = latency.Timeline(RATE)
    timeline.add_block(len(signal), len(signal) / RATE)  # t0 = 0
    found = latency.mic_onsets(signal, timeline, clicks)
    assert all(f is not None for f in found)
    for t, f in zip(clicks, found):
        assert abs((f - t) - 0.083) < 0.001


def test_mic_onsets_report_missing_clicks():
    clicks = [1.5, 2.3]
    signal = make_mic_signal([], delay_s=0.08, seconds=4)
    timeline = latency.Timeline(RATE)
    timeline.add_block(len(signal), len(signal) / RATE)
    assert latency.mic_onsets(signal, timeline, clicks) == [None, None]


def test_analyze_breaks_down_the_path():
    a = [1.0, 2.0, 3.0]
    b = [x + 0.012 for x in a]
    c = [x + 0.012 + 0.020 for x in a]
    d = [x + 0.012 + 0.020 + 0.045 for x in a[:2]] + [None]
    result = latency.analyze(a, b, c, d, mic_latency_s=0.010)
    parts = result["parts"]
    assert result["heard"] == 2 and result["clicks"] == 3
    assert parts["windows_and_loopback"]["median_ms"] == 12.0
    assert parts["our_buffer_and_send"]["median_ms"] == 20.0
    assert parts["radio_earbud_and_mic"]["median_ms"] == 45.0
    assert parts["total_upper"]["median_ms"] == 77.0
    assert parts["total"]["median_ms"] == 67.0
    assert result["per_click_ms"][2] == {"b": 12.0, "c": 32.0, "d": None}


def test_noise_before_first_click_raises_the_threshold():
    clicks = [1.5 + 0.8 * k for k in range(4)]
    signal = make_mic_signal(clicks, delay_s=0.08, seconds=5, gain=0.2)
    # Room noise: a loud 2 kHz-ish burst in the lead time and one between clicks,
    # weaker than the real clicks.
    wave = latency.click_waveform(RATE) * (0.03 / 0.5)
    for t in (0.6, 2.0):
        start = int(t * RATE)
        signal[start : start + len(wave)] += wave
    timeline = latency.Timeline(RATE)
    timeline.add_block(len(signal), len(signal) / RATE)
    found = latency.mic_onsets(signal, timeline, clicks)
    assert all(f is not None and abs((f - t) - 0.08) < 0.001 for t, f in zip(clicks, found))


def test_outliers_are_rejected():
    a = [1.0, 2.0, 3.0, 4.0, 5.0]
    d = [x + 0.075 for x in a[:4]] + [5.0 + 0.300]  # last one is room noise
    b = [x + 0.02 for x in a]
    c = [x + 0.04 for x in a]
    result = latency.analyze(a, b, c, d, mic_latency_s=0.0)
    assert result["rejected_outliers"] == 1 and result["heard"] == 4
    assert result["parts"]["total"]["median_ms"] == 75.0


def test_parse_sweep():
    assert latency.parse_sweep("15:2, 10:1,8") == [(15.0, 2), (10.0, 1), (8.0, 2)]
    assert latency.parse_sweep(None) == []


def test_segment_results_split_clicks_by_step():
    sweep = latency.Sweep([(15.0, 2), (8.0, 1)], 10.0, RATE, None, [1])
    sweep.segments = [
        {"buffer_ms": 15.0, "depth": 2, "start": 0.0, "end": 10.0,
         "health": {"underruns": 0}, "flushed": {1: 0}},
        {"buffer_ms": 8.0, "depth": 1, "start": 10.0, "end": 20.0,
         "health": {"underruns": 1}, "flushed": {1: 2}},
    ]
    a = [1.0 + k for k in range(19)]  # one click per second
    b = [x + 0.02 for x in a]
    c = [x + 0.02 + (0.024 if x < 10 else 0.017) for x in a]
    d = [None] * len(a)
    sends = [i * 0.0075 for i in range(int(20 / 0.0075))]
    results = latency.segment_results(sweep, a, b, c, d, 0.0, sends)
    assert [r["buffer_ms"] for r in results] == [15.0, 8.0]
    # clicks in the first 2.5 s and the last 0.4 s of a step are skipped
    assert results[0]["clicks"] == 7 and results[1]["clicks"] == 7
    assert results[0]["parts"]["our_buffer_and_send"]["median_ms"] == 24.0
    assert results[1]["parts"]["our_buffer_and_send"]["median_ms"] == 17.0
    assert results[1]["health"] == {"underruns": 1} and results[1]["flushed"] == {1: 2}
