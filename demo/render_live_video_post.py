"""Renders the captured output of the REAL posting run (demo/run_live_watch_post.sh capture file) to an mp4.
Nothing is typed or scripted into the frames: the text on screen is the captured program output at its real time.
Quiet gaps longer than 6 s are collapsed to 1.5 s and labeled on screen as shortened waits."""
import os, re, subprocess, sys, shutil
from PIL import Image, ImageDraw, ImageFont
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = sys.argv[1] if len(sys.argv) > 1 else "/tmp/demo-live-post-video"
shutil.rmtree(OUT, ignore_errors=True); os.makedirs(OUT + "/f")
cap = os.environ["LIVE_CAPTURE"]
lines = []
for raw in open(cap):
    m = re.match(r"\s*([0-9.]+) (.*)", raw.rstrip("\n"))
    if m:
        lines.append((float(m.group(1)), m.group(2)))
# gap compression: map real time -> video time, collapsing quiet gaps > 6s to 1.5s
GAPS = []
vlines, vt, prev = [], 0.0, 0.0
for rt, text in lines:
    gap = rt - prev
    if gap > 6.0:
        GAPS.append((vt, vt + 1.5))
        vt += 1.5
    else:
        vt += gap
    vlines.append((vt, text))
    prev = rt
total = vt + 2
open(OUT + "/capture.txt", "w").write("\n".join(f"{t:7.2f} {l}" for t, l in vlines))
F = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 18)
B = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf", 30)
W, H, FPS = 1280, 720, 10
def wrap(s, n=100): return [s[i:i+n] for i in range(0, len(s), n)] or [""]
def card(title, body):
    im = Image.new("RGB", (W, H), (14, 14, 18)); d = ImageDraw.Draw(im)
    d.text((60, 120), title, font=B, fill=(120, 255, 140))
    for i, b in enumerate(body): d.text((60, 220 + i * 34), b, font=F, fill=(225, 225, 225))
    return im
intro = card("ciwarden: LIVE unattended repair, real PR posted", ["Real failed GitHub Actions run on a public repo, real model (gemini-4-hydrogen, free tier),", "real sandboxed reproduction, real GitHub write: this run opened the pull request itself.", "",
  "Client-side free-tier limiter active: max 4 requests/min, 18/day hard stop; 45s pacing between model calls.", "",
  "View: the run's own hash-chained trace replayed at its recorded times; model output and timestamps are real.", "Quiet waits longer than 6s are shortened on screen and labeled; nothing is typed in."])
outro = card("What this showed", ["A live, unattended run: fetch the real failure, classify with the real model, reproduce in bwrap,",
  "verify the proposed fix twice in fresh copies, then open the real PR on GitHub (URL shown in the output).",
  "The earlier scripted PR #1 stays open and is labelled as scripted in the README.",
  "Bench + limits: bench/results/POSTCHANGE.md. Trap Pack: tests/trap-pack/RESULTS.md and RESULTS-MODEL.md."])
n = 0
def save(im):
    global n; im.save(f"{OUT}/f/{n:05d}.png"); n += 1
for _ in range(FPS * 7): save(intro)
def in_gap(t):
    return any(a <= t <= b for a, b in GAPS)
for k in range(int(total * FPS)):
    t = k / FPS
    vis = []
    for lt, l in vlines:
        if lt <= t: vis += wrap(l)
    vis = vis[-26:]
    im = Image.new("RGB", (W, H), (12, 12, 12)); d = ImageDraw.Draw(im)
    d.text((14, 8), f"$ bash demo/run_live_watch_post.sh      [t+{t:5.1f}s, captured output]", font=F, fill=(150, 150, 150))
    for i, l in enumerate(vis):
        col = (120, 255, 140) if l.startswith("==") else (255, 200, 80) if l.startswith(">>>") else (230, 230, 230)
        d.text((14, 40 + i * 24), l, font=F, fill=col)
    if in_gap(t):
        d.text((14, H - 30), "[wait shortened for the video; no model output hidden]", font=F, fill=(255, 170, 90))
    save(im)
for _ in range(FPS * 6): save(outro)
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-framerate", str(FPS), "-i", f"{OUT}/f/%05d.png", "-c:v", "libx264", "-pix_fmt", "yuv420p", f"{OUT}/demo-live.mp4"], check=True)
print(OUT + "/demo-live.mp4", round(n / FPS, 1), "s")
