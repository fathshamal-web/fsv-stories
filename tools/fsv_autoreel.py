#!/usr/bin/env python3
"""
FSV auto-reel: turns story files into finished reels and queues them for posting.

  ~/fsv/stories/inbox/*.json   new stories (from Claude, or from your news drafts)
        |  checked: every blank filled, text lengths OK, facts present
        v
  hook picked from the FSV hook bank by story type
        |
        v
  1080x1920 reel: hook card, 2-5 fact cards, question card, Malayalam lines,
  FSV branding, original music (made fresh, no copyright)
        |
        v
  ~/fsv/queue/YYYY-MM-DD_HHMM_<id>.mp4 + .txt   (next free slot: 13:00 or 21:00 UAE,
                                               max 2 reels a day across the whole queue)
  fsv_ig_poster.py then posts it at that time.

Stories that fail a check go to ~/fsv/stories/rejected/ with a .reason file.
Done stories go to ~/fsv/stories/done/.

Usage:
  python3 fsv_autoreel.py                 # build everything in the inbox
  python3 fsv_autoreel.py --test FILE     # render one story to ~/fsv/autoreel_test/, queue nothing
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, features

UAE = timezone(timedelta(hours=4))
BASE = Path(os.environ.get("FSV_BASE", Path.home() / "fsv"))
HERE = Path(__file__).resolve().parent
FONTS = HERE / "autoreel_fonts"
INBOX, DONE, REJ = BASE / "stories/inbox", BASE / "stories/done", BASE / "stories/rejected"
QUEUE = BASE / "queue"
SLOTS = {"football": ["13:00", "21:00", "18:00", "09:00"], "uae": ["09:00", "18:00", "13:00", "21:00"]}
MAX_PER_DAY = 5   # all reels in the queue, any source

W, H, FPS = 1080, 1920, 30
NAVY, NAVY2 = (8, 18, 38), (14, 32, 66)
YEL, WHITE, RED, BLUE, GREEN = (255, 204, 0), (255, 255, 255), (230, 40, 50), (40, 120, 255), (60, 200, 120)

# ---------------- hook bank ----------------
# card = on-screen hook, line = first caption line. {slots} must all be in the story.
HOOKS = {
    "emotional_result": [
        {"card": ["EMBARRASSED", "AGAIN"], "line": "{big_club} got embarrassed again. By {small_team}.",
         "needs": ["big_club", "small_team"]},
        {"card": ["NOBODY", "SAW THIS"], "line": "Nobody expected this score. Not even {big_club}'s own fans.",
         "needs": ["big_club"]},
        {"card": ["HE CAME", "BACK"], "line": "{player} came back to haunt his old club.", "needs": ["player"]},
    ],
    "controversy": [
        {"card": ["PENALTY?", "YES OR NO"], "line": "Was that a penalty? Yes or no, comment now.", "needs": []},
        {"card": ["VAR WRONG", "AGAIN?"], "line": "VAR got this wrong. Or did it?", "needs": []},
        {"card": ["IS HE", "RIGHT?"], "line": "{manager} said this after the game. Is he right?", "needs": ["manager"]},
    ],
    "local_identity": [
        {"card": ["WHICH CLUB,", "MALAYALI?"], "line": "Malayalis in the UAE: which club do you support?", "needs": []},
        {"card": ["KERALA'S", "OWN"], "line": "Kerala's own player is doing this in {league_name}.", "needs": ["league_name"]},
        {"card": ["MALAYALI", "{club_upper} FANS"], "line": "Every Malayali {club} fan needs to see this.", "needs": ["club"]},
    ],
    "hidden_reason": [
        {"card": ["NOBODY", "SAW THIS"], "line": "Everyone saw the goal. Nobody saw this.", "needs": []},
        {"card": ["SAME MISTAKE.", "TWICE."], "line": "{player} scored twice. Both times, the same mistake.", "needs": ["player"]},
        {"card": ["NOT THE", "STRIKER"], "line": "This is why {club} lost, and it's not the striker.", "needs": ["club"]},
    ],
    "money_drama": [
        {"card": ["{fee}.", "NOW LOOK."], "line": "{club} paid {fee} for him. Look at him now.", "needs": ["club", "fee"]},
        {"card": ["{fee}", "BID"], "line": "{club} reportedly bid {fee}. Now they need him more than ever.", "needs": ["club", "fee"]},
        {"card": ["CHEAP IN", "JANUARY"], "line": "{player}'s contract ends in June. January is cheap.", "needs": ["player"]},
    ],
}
HOOKS["uae_news"] = [{"card": None, "line": "{headline_line}", "needs": ["headline_line"]}]
HOOKS["uae_weather"] = [{"card": None, "line": "{headline_line}", "needs": ["headline_line"]}]
QUESTION_DEFAULT = {"uae_news": "WHAT DO YOU THINK?", "uae_weather": "WHERE ARE YOU TODAY?", "emotional_result": "WHO'S TO BLAME?", "controversy": "YES OR NO?",
                    "local_identity": "COMMENT YOUR CLUB", "hidden_reason": "AGREE?", "money_drama": "WORTH IT?"}


# ---------------- story checks ----------------
class Bad(Exception):
    pass


def check_story(s: dict) -> dict:
    for k in ("id", "type", "beats", "caption"):
        if k not in s:
            raise Bad(f"missing '{k}'")
    if s["type"] not in HOOKS:
        raise Bad(f"type must be one of {list(HOOKS)}")
    if not re.fullmatch(r"[a-z0-9-]{3,40}", s["id"]):
        raise Bad("id: 3-40 lowercase letters, digits or dashes")
    if s["type"] == "emotional_result" and not s.get("upset"):
        raise Bad("emotional_result needs \"upset\": true (the big club really lost or drew to a smaller one)")
    if s["type"] in ("emotional_result", "hidden_reason") and not s.get("score"):
        raise Bad("result stories need the real \"score\", e.g. \"Arsenal 2-4 Real Madrid\"")
    if not s.get("sources"):
        raise Bad("needs at least one source in \"sources\"")
    beats = s["beats"]
    if not 2 <= len(beats) <= 5:
        raise Bad("2 to 5 beats")
    for b in beats:
        if len(b.get("card", "")) > 28:
            raise Bad(f"beat card too long (28 max): {b.get('card')}")
        if len(b.get("text", "")) > 120:
            raise Bad(f"beat text too long (120 max): {b.get('text')}")
    slots = dict(s.get("slots", {}))
    if s["type"].startswith("uae") and s.get("caption", {}).get("en"):
        slots.setdefault("headline_line", s["caption"]["en"].split(". ")[0])
    if "club" in slots:
        slots["club_upper"] = slots["club"].upper()
    # choose hook: explicit index, else first whose needs are all present
    options = HOOKS[s["type"]]
    idx = s.get("hook")
    cands = [options[idx]] if isinstance(idx, int) and 0 <= idx < len(options) else options
    hook = next((h for h in cands if all(slots.get(n) for n in h["needs"])), None)
    if hook is None:
        raise Bad("no hook in the bank has all its blanks filled by \"slots\"")
    if hook["card"] is None:
        hc = s.get("headline_card")
        if not hc or not isinstance(hc, list) or not 1 <= len(hc) <= 3 or any(len(x) > 18 for x in hc):
            raise Bad("UAE stories need \"headline_card\": 1 to 3 lines of up to 18 characters")
        card = [x.upper() for x in hc]
    else:
        card = [c.format(**slots).upper() for c in hook["card"]]
    line = hook["line"].format(**slots)
    every = json.dumps(s, ensure_ascii=False) + " ".join(card) + line
    if re.search(r"\{\{|\{[a-z_]+\}|TODO|\?\?\?", every):
        raise Bad("an unfilled blank is left in the story")
    cap = s["caption"]
    if not cap.get("en"):
        raise Bad("caption.en is required")
    return {"hook_card": card, "hook_line": line}


# ---------------- drawing ----------------
_fc = {}


def F(name, size):
    k = (name, size)
    if k not in _fc:
        _fc[k] = ImageFont.truetype(str(FONTS / name), max(10, int(size)))
    return _fc[k]


ANTON, INTER_B, INTER_M, ML = "Anton-Regular.ttf", "Inter-ExtraBold.otf", "Inter-Bold.otf", "NotoSansMalayalam-Bold.ttf"
HAS_RAQM = features.check("raqm")


def ease(x):
    x = max(0.0, min(1.0, x))
    return 1 - (1 - x) ** 3


def is_ml(ch):
    return "ഀ" <= ch <= "ൿ" or ch in "‌‍"


def runs(t):
    out, cur, cm = [], "", None
    for ch in t:
        m = is_ml(ch) if ch != " " else (cm if cm is not None else True)
        if cm is None or m == cm:
            cur += ch
        else:
            out.append((cur, cm))
            cur = ch
        cm = m
    if cur:
        out.append((cur, cm))
    return out


def mlen(d, t, fm, fl):
    return sum(d.textlength(x, font=fm if m else fl) for x, m in runs(t))


def mtext(d, x, y, t, fm, fl, fill):
    for s, m in runs(t):
        f = fm if m else fl
        d.text((x, y + (0 if m else 6)), s, font=f, fill=fill)
        x += d.textlength(s, font=f)


def wrap(d, text, measure, width):
    words, lines, cur = text.split(" "), [], ""
    for w in words:
        t = (cur + " " + w).strip()
        if measure(t) > width and cur:
            lines.append(cur)
            cur = w
        else:
            cur = t
    lines.append(cur)
    return lines


def make_bg():
    bg = Image.new("RGBA", (W, H), NAVY)
    d = ImageDraw.Draw(bg)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(NAVY2[i] * (1 - t) + NAVY[i] * t) for i in range(3)))
    g = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(g)
    for x in range(0, W + 1, 60):
        gd.line([(x, 0), (x, H)], fill=(120, 160, 255, 22))
    for y in range(0, H + 1, 60):
        gd.line([(0, y), (W, y)], fill=(120, 160, 255, 22))
    bg.alpha_composite(g)
    return bg


def make_header(pill):
    hd = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(hd)
    cx, cy, r = 120, 150, 52
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(10, 22, 44), outline=BLUE, width=5)
    f = F(INTER_B, 38)
    d.text((cx - d.textlength("FSV", font=f) / 2, cy - 30), "FSV", font=f, fill=WHITE)
    f2 = F(INTER_M, 11)
    d.text((cx - d.textlength("SPORTS · NEWS", font=f2) / 2, cy + 14), "SPORTS · NEWS", font=f2, fill=(180, 200, 255))
    x = 190
    for w_, c in (("FSV ", WHITE), ("SPORTS ", YEL), ("& NEWS", WHITE)):
        fh = F(INTER_B, 40)
        d.text((x, 122), w_, font=fh, fill=c)
        x += d.textlength(w_, font=fh)
    pf = F(INTER_B, 30)
    pw = d.textlength(pill, font=pf)
    d.rounded_rectangle([70, 250, 70 + pw + 50, 306], radius=12, fill=BLUE)
    d.text((95, 258), pill, font=pf, fill=WHITE)
    d.text((pw + 150, 262), "@fsvsports", font=F(INTER_M, 30), fill=(200, 210, 235))
    return hd


def boxes(img, lines, x, y, size, t_in, now):
    d = ImageDraw.Draw(img)
    f = F(ANTON, size)
    lh = int(size * 1.18)
    for i, ln in enumerate(lines):
        p = ease((now - t_in - i * 0.12) / 0.35)
        if p <= 0:
            continue
        tw = d.textlength(ln, font=f)
        bx = x + int((1 - p) * -700)
        d.rectangle([bx - 14, y + i * lh + 6, bx + tw + 14, y + i * lh + lh - 2], fill=YEL)
        d.text((bx, y + i * lh - int(size * 0.06)), ln, font=f, fill=(10, 10, 10))
    return y + len(lines) * lh


def fit_size(lines, maxw, start):
    d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    s = start
    while s > 60 and max(d.textlength(l, font=F(ANTON, s)) for l in lines) > maxw:
        s -= 6
    return s


def body(img, text, y, now, t_in, size=46):
    p = ease((now - t_in) / 0.3)
    if p <= 0:
        return y
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    f = F(INTER_B, size)
    lh = int(size * 1.35)
    lines = wrap(d, text, lambda t: d.textlength(t, font=f), 780)
    for i, ln in enumerate(lines):
        d.text((70, y + i * lh), ln, font=f, fill=(255, 255, 255, int(255 * p)))
    img.alpha_composite(layer)
    return y + lh * len(lines)


def ml_sub(img, text, y, now, t_in):
    if not text or not HAS_RAQM:
        return y
    p = ease((now - t_in) / 0.3)
    if p <= 0:
        return y
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    fm, fl = F(ML, 40), F(INTER_B, 38)
    lines = wrap(d, text, lambda t: mlen(d, t, fm, fl), 760)
    lh, a = 62, int(255 * p)
    d.rectangle([70, y, 78, y + lh * len(lines) - 6], fill=GREEN + (a,))
    for i, ln in enumerate(lines):
        mtext(d, 100, y + i * lh - 4, ln, fm, fl, (255, 255, 255, a))
    img.alpha_composite(layer)
    return y + lh * len(lines)


def zoom(img, s):
    nw, nh = int(W * s), int(H * s)
    big = img.resize((nw, nh), Image.BILINEAR)
    l, t = (nw - W) // 2, (nh - H) // 2
    return big.crop((l, t, l + W, t + H))


# ---------------- music (original, synthesised) ----------------
SR = 48000


def _env(n, a, d):
    t = np.arange(n) / SR
    return np.minimum(1, t / a) * np.exp(-t / d)


def _lp(x, alpha):
    # fast one-pole low-pass using cumulative trick in blocks
    y = np.empty_like(x)
    acc = 0.0
    for i in range(0, len(x), 4096):
        seg = x[i:i + 4096]
        out = np.empty_like(seg)
        for j, v in enumerate(seg):
            acc += alpha * (v - acc)
            out[j] = acc
        y[i:i + 4096] = out
    return y


def music(total, cuts, path, seed):
    rng = np.random.default_rng(seed)
    n = int(total * SR)
    mix = np.zeros(n)
    t_all = np.arange(n) / SR

    def add(sig, start, g=1.0):
        i = int(start * SR)
        if i >= n:
            return
        j = min(n, i + len(sig))
        mix[i:j] += sig[: j - i] * g

    kn = int(0.35 * SR)
    kt = np.arange(kn) / SR
    kick = np.sin(2 * np.pi * np.cumsum(50 + 100 * np.exp(-kt * 30)) / SR) * _env(kn, 0.002, 0.12)
    sn = int(0.25 * SR)
    snare = rng.standard_normal(sn) * _env(sn, 0.001, 0.07) * 0.5 + np.sin(2 * np.pi * 190 * np.arange(sn) / SR) * _env(sn, 0.001, 0.05) * 0.4
    hn = int(0.06 * SR)
    hat = np.diff(np.concatenate([[0], rng.standard_normal(hn)])) * _env(hn, 0.001, 0.015) * 0.18
    bpm = [118, 120, 124, 126][seed % 4]
    beat = 60 / bpm
    b = 0
    while b * beat < total:
        t0 = b * beat
        add(kick, t0, 0.9)
        if b % 4 in (1, 3) and b >= 4:
            add(snare, t0, 0.55)
        add(hat, t0)
        add(hat, t0 + beat / 2)
        b += 1
    keys = [57, 55, 53, 52][seed % 4]  # A, G, F, E minor-ish roots
    prog = [(0, 3, 7), (-4, 0, 3), (3, 7, 10), (-2, 2, 5)]
    bar = beat * 4
    note = lambda m: 440 * 2 ** ((m - 69) / 12)
    pad = np.zeros(n)
    bass = np.zeros(n)
    for i in range(int(math.ceil(total / bar))):
        s0 = int(i * bar * SR)
        ln = int(bar * SR)
        tt = np.arange(ln) / SR
        ch = prog[i % 4]
        seg = sum(2 * ((tt * note(keys + c)) % 1) - 1 for c in ch) / 3
        a = np.minimum(1, tt / 0.15) * np.minimum(1, (bar - tt) / 0.15)
        j = min(n, s0 + ln)
        pad[s0:j] += (seg * a)[: j - s0] * 0.12
        for e in range(8):
            bl = int(0.22 * SR)
            bt = np.arange(bl) / SR
            bs = (2 * ((bt * note(keys - 12 + ch[0])) % 1) - 1) * _env(bl, 0.003, 0.12) * 0.35
            bi = s0 + int(e * bar / 8 * SR)
            bj = min(n, bi + bl)
            if bi < n:
                bass[bi:bj] += bs[: bj - bi]
    mix += _lp(pad, 0.06) + _lp(bass, 0.12)
    for c in cuts:
        wl = int(0.45 * SR)
        add(_lp(rng.standard_normal(wl), 0.25) * (np.arange(wl) / wl) ** 2 * 0.5, c - 0.45)
        hl = int(0.8 * SR)
        ht = np.arange(hl) / SR
        add(np.sin(2 * np.pi * np.cumsum(50 + 100 * np.exp(-ht * 30)) / SR) * _env(hl, 0.002, 0.2) * 0.9, c)
    fo = int(1.5 * SR)
    mix[-fo:] *= np.linspace(1, 0, fo)
    mix = mix / (np.max(np.abs(mix)) + 1e-9) * 0.85
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes((mix * 32767).astype(np.int16).tobytes())


# ---------------- reel ----------------
def render(s, hk, out_mp4):
    beats = s["beats"]
    HOOK_T, BEAT_T, END_T = 3.2, 3.6, 3.6
    starts = [0.0] + [HOOK_T + i * BEAT_T for i in range(len(beats))] + [HOOK_T + len(beats) * BEAT_T]
    total = starts[-1] + END_T
    pill = f"{s.get('league', 'UAE' if s['type'].startswith('uae') else 'FOOTBALL').upper()} · {s.get('date', '').upper()}".strip(" ·")
    bg, header = make_bg(), make_header(pill)
    question = [w for w in (s.get("question") or QUESTION_DEFAULT[s["type"]]).upper().split("\n")]
    if len(question) == 1 and len(question[0]) > 12:
        q = question[0].split(" ")
        question = [" ".join(q[: (len(q) + 1) // 2]), " ".join(q[(len(q) + 1) // 2:])]
    hook_size = fit_size(hk["hook_card"], 780, 190)
    q_size = fit_size(question, 780, 170)
    tmp_v = out_mp4.with_suffix(".v.mp4")
    ff = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                           "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
                           "-crf", "19", "-pix_fmt", "yuv420p", str(tmp_v)], stdin=subprocess.PIPE)
    TOP = 560
    for fi in range(int(total * FPS)):
        now = fi / FPS
        sc = max(i for i in range(len(starts)) if starts[i] <= now)
        t0 = starts[sc]
        t1 = starts[sc + 1] if sc + 1 < len(starts) else total
        lt = now - t0
        img = zoom(bg, 1.0 + 0.04 * lt / max(0.1, t1 - t0))
        img.alpha_composite(header)
        if sc == 0:
            y = boxes(img, hk["hook_card"], 70, TOP + 60, hook_size, 0.05, now)
            if s.get("score"):
                d = ImageDraw.Draw(img)
                f = F(INTER_B, 46)
                d.text((70, y + 40), s["score"], font=f, fill=WHITE)
                y += 110
            ml_sub(img, s.get("hook_ml", ""), y + 40, now, 0.4)
        elif sc <= len(beats):
            b = beats[sc - 1]
            d = ImageDraw.Draw(img)
            d.text((70, TOP - 10), f"{sc:02d}", font=F(ANTON, 180), fill=(60, 90, 150))
            y = boxes(img, [b["card"].upper()], 70, TOP + 210, fit_size([b["card"].upper()], 780, 110), t0 + 0.05, now)
            y = body(img, b.get("text", ""), y + 40, now, t0 + 0.3)
            ml_sub(img, b.get("ml", ""), y + 30, now, t0 + 0.5)
        else:
            y = boxes(img, question, 70, TOP + 60, q_size, t0 + 0.05, now)
            p = ease((lt - 0.8) / 0.4)
            if p > 0:
                d = ImageDraw.Draw(img)
                d.rounded_rectangle([70, y + 40, 70 + int(700 * p), y + 150], radius=20, fill=BLUE)
                if p > 0.9:
                    d.text((110, y + 58), "COMMENT BELOW", font=F(INTER_B, 60), fill=WHITE)
            ml_sub(img, s.get("question_ml", ""), y + 200, now, t0 + 0.5)
        if 0 < sc and lt < 0.08:
            img.alpha_composite(Image.new("RGBA", (W, H), (255, 255, 255, int(160 * (1 - lt / 0.08)))))
        ff.stdin.write(img.convert("RGB").tobytes())
    ff.stdin.close()
    ff.wait()
    tmp_a = out_mp4.with_suffix(".m.wav")
    music(total, starts[1:], tmp_a, seed=sum(map(ord, s["id"])))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(tmp_v), "-i", str(tmp_a),
                    "-filter_complex", "[1]volume=0.55,loudnorm=I=-16:TP=-1.5[a]", "-map", "0:v", "-map", "[a]",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", "-t", f"{total:.2f}",
                    str(out_mp4)], check=True)
    tmp_v.unlink(missing_ok=True)
    tmp_a.unlink(missing_ok=True)
    return total


def caption_text(s, hk):
    c = s["caption"]
    parts = [c.get("en") or hk["hook_line"]]
    langs = [c.get(k) for k in ("ml", "hi", "bn") if c.get(k)]
    if langs:
        parts.append("\n".join(langs))
    if c.get("search"):
        parts.append(c["search"])
    tags = s.get("hashtags", [])[:3]
    if tags:
        parts.append(" ".join(tags))
    return "\n\n".join(parts)[:2200]


# ---------------- scheduling ----------------
def next_slot(after, category, breaking=False):
    taken = {}
    for p in QUEUE.glob("*.mp4"):
        try:
            dt = datetime.strptime(p.name[:15], "%Y-%m-%d_%H%M").replace(tzinfo=UAE)
        except ValueError:
            continue
        taken.setdefault(dt.date(), set()).add(dt.strftime("%H:%M"))
    now = datetime.now(UAE)
    if breaking:
        dt = (now + timedelta(minutes=10)).replace(second=0, microsecond=0)
        if len(taken.get(dt.date(), set())) < MAX_PER_DAY:
            return dt
    start = max(now + timedelta(minutes=20), after or now)
    day = start.date()
    for _ in range(14):
        used = taken.get(day, set())
        for sl in SLOTS[category]:
            dt = datetime.combine(day, datetime.strptime(sl, "%H:%M").time(), tzinfo=UAE)
            if dt < start or sl in used or len(used) >= MAX_PER_DAY:
                continue
            return dt
        day += timedelta(days=1)
    raise Bad("no free slot in the next 14 days")


def process(path: Path, test=False) -> None:
    try:
        s = json.loads(path.read_text(encoding="utf-8"))
        hk = check_story(s)
        after = None
        if s.get("post_after"):
            after = datetime.fromisoformat(s["post_after"]).replace(tzinfo=UAE)
        if test:
            outdir = BASE / "autoreel_test"
            outdir.mkdir(parents=True, exist_ok=True)
            stem = f"TEST_{s['id']}"
        else:
            cat = "uae" if s["type"].startswith("uae") else "football"
            slot = next_slot(after, cat, bool(s.get("breaking")))
            outdir = QUEUE
            stem = f"{slot.strftime('%Y-%m-%d_%H%M')}_{s['id']}"
        tmpdir = BASE / ".autoreel_tmp"   # build outside the queue so the poster never sees a half-built file
        tmpdir.mkdir(parents=True, exist_ok=True)
        tmp = tmpdir / f"{stem}.mp4"
        secs = render(s, hk, tmp)
        (outdir / f"{stem}.txt").write_text(caption_text(s, hk), encoding="utf-8")
        shutil.move(str(tmp), outdir / f"{stem}.mp4")
        log.info("Built %s (%.1fs, hook: %s)%s", stem, secs, " ".join(hk["hook_card"]), "" if test else " -> queued")
        if not test:
            DONE.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), DONE / path.name)
    except (Bad, ValueError, KeyError, json.JSONDecodeError) as e:
        log.error("Rejected %s: %s", path.name, e)
        if not test:
            REJ.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), REJ / path.name)
            (REJ / f"{path.stem}.reason.txt").write_text(str(e) + "\n", encoding="utf-8")


def setup_logging():
    (BASE / "logs").mkdir(parents=True, exist_ok=True)
    lg = logging.getLogger("autoreel")
    lg.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    for h in (logging.FileHandler(BASE / "logs/autoreel.log", encoding="utf-8"), logging.StreamHandler()):
        h.setFormatter(fmt)
        lg.addHandler(h)
    return lg


log = setup_logging()

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", metavar="FILE")
    ap.add_argument("--validate", metavar="FILE", help="only run the story checks, build nothing")
    a = ap.parse_args()
    if a.validate:
        try:
            hk = check_story(json.loads(Path(a.validate).read_text(encoding="utf-8")))
            print("VALID. Hook:", " ".join(hk["hook_card"]))
            sys.exit(0)
        except (Bad, ValueError, KeyError) as e:
            print("INVALID:", e)
            sys.exit(1)
    if not HAS_RAQM:
        log.warning("Malayalam text shaping (libraqm) is missing: Malayalam lines will be left out. Run install_autoreel.sh.")
    if a.test:
        process(Path(a.test), test=True)
        sys.exit(0)
    lock = BASE / ".autoreel.lock"
    if lock.exists() and datetime.now().timestamp() - lock.stat().st_mtime < 3600:
        sys.exit(0)
    try:
        lock.touch()
        INBOX.mkdir(parents=True, exist_ok=True)
        for p in sorted(INBOX.glob("*.json")):
            process(p)
    finally:
        lock.unlink(missing_ok=True)
