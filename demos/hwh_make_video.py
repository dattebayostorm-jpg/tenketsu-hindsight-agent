"""Build the HWH demo video from hwh_video/raw.mp4 + timeline.json: title card, run 1, run 2 (memory), results,
outro, with captions and an edge-tts narration. Blurs Excel's recent-files list (it shows a local path)."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "agent"))

import asyncio
import json
import os
import subprocess

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
V = os.path.join(HERE, "hwh_video")
W, H = 1920, 1200
VOICE = "en-US-AndrewNeural"
LEAD = float(os.environ.get("LEAD", "2.6"))
BLUR = {1: 11.0, 3: 4.5}     # seconds (from the clip start) that Excel's recent-files list / path tooltip is visible   # skip the moment before Excel is on screen (the desktop behind it)
TL = json.load(open(os.path.join(V, "timeline.json")))
R1, R2 = TL["runs"][0], TL["runs"][1]
TOTAL = R1["check"]["B7"]
T1, T2 = R1["end"] - R1["start"], R2["end"] - R2["start"]      # real stopwatch time, including opening Excel


def font(size, bold=False):
    for f in (("segoeuib.ttf" if bold else "segoeui.ttf"), "arial.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except Exception:
            continue
    return ImageFont.load_default()


def card(name, lines, sub=None):
    im = Image.new("RGB", (W, H), (11, 16, 32))
    d = ImageDraw.Draw(im)
    for i in range(H):                                       # soft blue glow from the top
        a = max(0, 60 - i // 12)
        d.line([(0, i), (W, i)], fill=(11 + a // 3, 16 + a // 2, 32 + a))
    y = 360 if sub is None else 300
    for text, size, bold, col in lines:
        f = font(size, bold)
        tw = d.textlength(text, font=f)
        d.text(((W - tw) / 2, y), text, font=f, fill=col)
        y += int(size * 1.45)
    if sub:
        y += 30
        for row in sub:
            f = font(40)
            tw = d.textlength(row, font=f)
            d.text(((W - tw) / 2, y), row, font=f, fill=(170, 190, 220))
            y += 62
    p = os.path.join(V, name + ".png")
    im.save(p)
    return p


def caption(name, top, bottom):
    """Transparent overlay: dark pill at the bottom with two lines."""
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    f1, f2 = font(46, True), font(34)
    w1, w2 = d.textlength(top, font=f1), d.textlength(bottom, font=f2)
    bw = max(w1, w2) + 90
    x0, y0 = (W - bw) / 2, H - 230
    d.rounded_rectangle([x0, y0, x0 + bw, y0 + 165], radius=36, fill=(15, 23, 42, 225))
    d.text(((W - w1) / 2, y0 + 22), top, font=f1, fill=(255, 255, 255))
    d.text(((W - w2) / 2, y0 + 95), bottom, font=f2, fill=(125, 200, 255))
    p = os.path.join(V, name + ".png")
    im.save(p)
    return p


async def tts(text, out):
    import edge_tts
    await edge_tts.Communicate(text, VOICE, rate="+4%").save(out)


def dur(p):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p],
                         capture_output=True, text=True).stdout.strip()
    return float(out or 0)


def ff(*args):
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], check=True)


SEGMENTS = [
    ("card", card("c1", [("Tenketsu One", 110, True, (255, 255, 255)),
                         ("An AI agent that remembers your computer", 54, False, (125, 200, 255))],
                  ["Windows computer-use agent  +  Hindsight memory", "HackwithHyderabad 4.0"]),
     "Most AI agents treat every task like the first time. Tenketsu One remembers. "
     "Here it builds a monthly budget in Excel from one sentence, and then does it again from memory."),
    ("run", (R1["start"] + LEAD, R1["end"] + 2.5),
     caption("cap1", "Run 1: one sentence in, a full budget out (%.1f s)" % T1,
             "Hindsight finds a similar past success, the AI adapts it, every press goes through Windows"),
     "Run one. One sentence: open Excel, make a monthly budget with five items, a SUM total, and a bold header. "
     "Hindsight finds a similar task it did before, so the AI only adapts the numbers. "
     "Most clicks go straight through Windows, without moving my mouse. Total: %s." % TOTAL),
    ("card", card("c2", [("Same task again", 90, True, (255, 255, 255)),
                         ("Replayed straight from Hindsight memory. No AI call.", 50, False, (125, 200, 255))]),
     "Now the exact same task again."),
    ("run", (R2["start"] + LEAD, R2["end"] + 2.5),
     caption("cap2", "Run 2: replayed from memory (%.1f s, no AI)" % T2,
             "Same correct result: Total %s from the SUM formula" % TOTAL),
     "This time there is no planning at all. The steps come straight from memory, and the result is the same."),
    ("card", card("c3", [("What memory does", 84, True, (255, 255, 255))],
                  ["63 of 82 tasks learned across 21 apps (Word, Excel, VS Code, Store...)",
                   "Most learned tasks replay in 0.6 to 1.8 seconds",
                   "Works on custom-drawn apps too: local OCR + vision only for icons",
                   "Security memory: alerts, false alarms and blocked attackers",
                   "Risky clicks blocked in code. Esc twice stops everything."]),
     "I let it learn the apps on my laptop. Sixty three tasks across twenty one apps now replay in under two "
     "seconds. It also works on apps that draw their own buttons, and it keeps a security memory of alerts. "
     "Risky clicks like delete or send are blocked in code, and pressing escape twice stops everything."),
    ("card", card("c4", [("github.com/dattebayostorm-jpg/tenketsu-hindsight-agent", 52, True, (255, 255, 255)),
                         ("Built with Hindsight memory by Vectorize", 44, False, (125, 200, 255))]),
     "The code is open source. Link in the description. Thanks for watching."),
]


def main():
    parts = []
    for i, seg in enumerate(SEGMENTS):
        kind, a, b = seg[0], seg[1], seg[2]
        text = seg[-1]
        mp3 = os.path.join(V, "n%d.mp3" % i)
        asyncio.run(tts(text, mp3))
        nd = dur(mp3) + 0.6
        out = os.path.join(V, "p%d.mp4" % i)
        if kind == "card":
            ff("-loop", "1", "-t", "%.2f" % max(4.0, nd), "-i", a, "-i", mp3, "-filter_complex",
               "[1:a]apad[a]", "-map", "0:v", "-map", "[a]", "-t", "%.2f" % max(4.0, nd),
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30", "-c:a", "aac", "-ar", "44100", out)
        else:
            s, e = a
            seglen = e - s
            length = max(seglen, nd)
            # blur Excel's recent-files list (local file paths) during the first seconds of each run
            vf = ("[0:v]trim=start=%.2f:end=%.2f,setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop_duration=%.2f[v0];"
                  "[v0]split[m][b];[b]crop=1640:300:220:560,boxblur=25:2[bl];"
                  "[m][bl]overlay=220:560:enable='lt(t,%.2f)'[v1];[v1][1:v]overlay=0:0[v]"
                  % (s, e, max(0.0, nd - seglen), BLUR.get(i, 3.0)))
            ff("-i", os.path.join(V, "raw.mp4"), "-i", b, "-i", mp3, "-filter_complex",
               vf + ";[2:a]apad[a]", "-map", "[v]", "-map", "[a]", "-t", "%.2f" % length,
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", "30", "-c:a", "aac", "-ar", "44100", out)
        parts.append(out)
        print("part", i, kind, "%.1fs" % dur(out), flush=True)
    lst = os.path.join(V, "list.txt")
    open(lst, "w").write("".join("file '%s'\n" % p.replace("\\", "/") for p in parts))
    final = os.path.join(V, "tenketsu_hindsight_demo.mp4")
    ff("-f", "concat", "-safe", "0", "-i", lst, "-c", "copy", final)
    print("FINAL", final, "%.1fs" % dur(final))


if __name__ == "__main__":
    main()
