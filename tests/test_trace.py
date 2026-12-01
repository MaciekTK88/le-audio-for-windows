from leaudio import trace

FRAME_MS = 7.5


def timeline(late=None, frames=40):
    """Sends every 7.5 ms; per interval OUT done +1 ms, NOCP +6 ms, flow +6.2 ms.
    `late` = (interval index, hop, extra ms) delays one hop and everything after."""
    sends, out, nocp, flow = [], [], [], []
    t = 0.0
    for i in range(frames):
        sends.append(t)
        extra = {"usb_out": 0.0, "controller": 0.0, "loop": 0.0, "ours": 0.0}
        if late and late[0] == i:
            extra[late[1]] = late[2] / 1000
        o = t + 0.001 + extra["usb_out"]
        n = t + 0.006 + extra["usb_out"] + extra["controller"]
        f = n + 0.0002 + extra["loop"]
        out.append(o)
        nocp.append(n)
        flow.append(f)
        t = f + 0.0013 + extra["ours"]
    return sends, out, nocp, flow


def test_normal_intervals_have_no_gaps():
    result = trace.explain(*timeline(), FRAME_MS)
    assert result["gaps"] == 0
    assert result["normal_median_ms"] == {"usb_out": 1.0, "controller": 5.0, "loop": 0.2, "ours": 1.3}


def test_each_late_hop_is_named():
    for hop in trace.HOPS:
        result = trace.explain(*timeline(late=(20, hop, 10.5)), FRAME_MS)
        assert result["gaps"] == 1, hop
        gap = result["gap_list"][0]
        assert gap["late"] == hop, (hop, gap)
        assert abs(gap["gap_ms"] - 18.0) < 0.01


def test_tracer_hooks_without_usb_transport():
    class Queue:
        def __init__(self):
            self.handlers = []

        def on(self, _name, handler):
            self.handlers.append(handler)

    class Pacer:
        queue = Queue()

    tracer = trace.CompletionTracer(object(), [Pacer()], clock=lambda: 1.0)
    Pacer.queue.handlers[0]()
    tracer.sent(0.5)
    assert tracer.flow == [1.0] and tracer.sends == [0.5]


def test_missed_slots_counts_events_without_an_sdu():
    from leaudio import play

    assert play.missed_slots(5.0, 667, 7.5) == 0  # 666.7 events in 5 s
    assert play.missed_slots(5.0, 660, 7.5) == 7
